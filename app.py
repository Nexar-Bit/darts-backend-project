import json
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
import re
import os
from dotenv import load_dotenv

load_dotenv()

import os
print("OPENAI_API_KEY present:", bool(os.getenv("OPENAI_API_KEY")))

print("FASTAPI PYTHON:", sys.executable)

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, UploadFile, HTTPException, Query, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles


# -------------------------
# Storage root (Render disk)
# -------------------------
# If you attach a Render Disk at /data, this will be persistent.
# Locally, /data usually doesn't exist, so it falls back to the project root.
ROOT = Path(__file__).resolve().parents[1]
PERSIST_ROOT = Path(os.getenv("DATA_DIR", "/data"))

BASE_DIR = PERSIST_ROOT if PERSIST_ROOT.exists() else ROOT

UPLOADS_DIR = BASE_DIR / "uploads"
RESULTS_DIR = BASE_DIR / "results"
DB_PATH = BASE_DIR / "engine.db"

RUN_ENGINE = ROOT / "run_engine.py"
COMBINE_VIEWS = ROOT / "combine_views.py"
BUILD_COMBINED = ROOT / "build_combined_outputs.py"

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

# -------------------------
# Upload limits
# -------------------------
MAX_UPLOAD_BYTES = 400 * 1024 * 1024  # 400MB
MAX_VIDEO_SECONDS = 70.0  # 1:10

# Transcode settings (big speed win)
TRANSCODE_HEIGHT = 720
TRANSCODE_FPS = 30
DELETE_ORIGINAL_AFTER_TRANSCODE = True  # set False if you want to keep originals


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    db_init()
    
    # Verify critical dependencies
    try:
        import imageio_ffmpeg
        print(f"✓ imageio-ffmpeg is installed (version: {imageio_ffmpeg.__version__ if hasattr(imageio_ffmpeg, '__version__') else 'unknown'})")
    except ImportError:
        print("⚠ WARNING: imageio-ffmpeg is not installed. Video duration validation will fail.")
        print("   Install it with: pip install imageio-ffmpeg")
    
    yield
    # Shutdown (if needed)


app = FastAPI(title="Darts Analysis API", version="0.8.0", lifespan=lifespan)

# -------------------------
# CORS (ONE place only)
# -------------------------
# Allow CORS origins from environment variable (comma-separated) or use defaults
_cors_env = os.getenv("CORS_ORIGINS", "")
if _cors_env:
    ALLOWED_ORIGINS = [origin.strip() for origin in _cors_env.split(",") if origin.strip()]
else:
    ALLOWED_ORIGINS = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://darts-mvp.vercel.app",
        # Add your real frontend domain(s) here:
        # "https://prodartscoach.com",
        # "https://www.prodartscoach.com",
    ]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve result files (overlays, PDFs, JSON)
app.mount("/results", StaticFiles(directory=str(RESULTS_DIR)), name="results")


# -------------------------
# Video duration helpers
# -------------------------
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def _parse_duration_from_ffmpeg_stderr(stderr: str) -> Optional[float]:
    if not stderr:
        return None
    m = _DURATION_RE.search(stderr)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2))
    ss = float(m.group(3))
    return hh * 3600 + mm * 60 + ss


def get_video_duration_seconds(path: Path) -> float:
    """
    Uses imageio-ffmpeg binary for portability.
    Tries ffprobe if present next to ffmpeg, otherwise falls back to parsing ffmpeg output.
    """
    try:
        import imageio_ffmpeg
    except ImportError:
        raise RuntimeError(
            "imageio-ffmpeg is required to validate duration. "
            "Please install it with: pip install imageio-ffmpeg"
        )
    except Exception as e:
        raise RuntimeError(f"imageio-ffmpeg is required to validate duration: {e}") from e

    ffmpeg_exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
    ffprobe_exe = ffmpeg_exe.with_name("ffprobe.exe" if ffmpeg_exe.name.endswith(".exe") else "ffprobe")

    if ffprobe_exe.exists():
        cmd = [
            str(ffprobe_exe),
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode == 0:
            out = (p.stdout or "").strip()
            try:
                return float(out)
            except Exception:
                pass

    cmd2 = [str(ffmpeg_exe), "-i", str(path)]
    p2 = subprocess.run(cmd2, capture_output=True, text=True)
    dur = _parse_duration_from_ffmpeg_stderr(p2.stderr or "")
    if dur is None:
        raise RuntimeError("Could not detect video duration")
    return dur


def save_upload_with_limit(upload: UploadFile, dest: Path, max_bytes: int) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    try:
        with dest.open("wb") as f:
            while True:
                chunk = upload.file.read(1024 * 1024)  # 1MB chunks
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File too large. Max is {max_bytes // (1024 * 1024)}MB.",
                    )
                f.write(chunk)
        return written
    except HTTPException:
        try:
            if dest.exists():
                dest.unlink()
        except Exception:
            pass
        raise
    except Exception as e:
        try:
            if dest.exists():
                dest.unlink()
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"Failed to save upload: {type(e).__name__}: {e}")


# -------------------------
# Transcode helper (major speed win)
# -------------------------
def transcode_to_working_mp4(src: Path, dst: Path) -> None:
    """
    Creates a smaller, analysis-friendly mp4:
    - 720p
    - 30fps
    - H.264
    """
    try:
        import imageio_ffmpeg
    except Exception as e:
        raise RuntimeError("imageio-ffmpeg is required to transcode") from e

    ffmpeg_exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
    dst.parent.mkdir(parents=True, exist_ok=True)

    # scale to height=720, keep aspect ratio (width auto, divisible by 2)
    vf = f"scale=-2:{TRANSCODE_HEIGHT}"

    cmd = [
        str(ffmpeg_exe),
        "-y",
        "-i", str(src),
        "-vf", vf,
        "-r", str(TRANSCODE_FPS),
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "23",
        "-c:a", "aac",
        "-b:a", "128k",
        str(dst),
    ]

    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg transcode failed. STDERR tail: {(p.stderr or '')[-1200:]}")


# -------------------------
# SQLite helpers
# -------------------------
def db_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table});").fetchall()
    for r in rows:
        if (r["name"] if isinstance(r, sqlite3.Row) else r[1]) == column:
            return True
    return False


def db_init() -> None:
    conn = db_conn()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
              job_id TEXT PRIMARY KEY,
              user_id TEXT NOT NULL,
              created_at_unix REAL NOT NULL,
              original_filename TEXT,
              upload_ext TEXT,
              upload_path TEXT,
              status TEXT NOT NULL,
              progress REAL,
              stage TEXT,
              error_message TEXT,
              overlay_url TEXT,
              analysis_url TEXT,
              practice_plan_url TEXT,
              practice_plan_txt_url TEXT,
              lesson_plan_url TEXT,
              throws_detected INTEGER
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_user_created ON jobs(user_id, created_at_unix DESC);")

        if not _column_exists(conn, "jobs", "lesson_plan_url"):
            conn.execute("ALTER TABLE jobs ADD COLUMN lesson_plan_url TEXT;")

        conn.commit()
    finally:
        conn.close()


def db_insert_job(
    job_id: str,
    user_id: str,
    created_at_unix: float,
    original_filename: str,
    upload_ext: str,
    upload_path: str,
) -> None:
    conn = db_conn()
    try:
        conn.execute(
            """
            INSERT INTO jobs (
              job_id, user_id, created_at_unix, original_filename, upload_ext, upload_path,
              status, progress, stage, error_message,
              overlay_url, analysis_url, practice_plan_url, practice_plan_txt_url, lesson_plan_url, throws_detected
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                job_id, user_id, created_at_unix, original_filename, upload_ext, upload_path,
                "queued", 0.0, "starting", None,
                None, None, None, None, None, None
            )
        )
        conn.commit()
    finally:
        conn.close()


def db_update_job_status(job_id: str, status: str, progress: Optional[float] = None, stage: Optional[str] = None) -> None:
    conn = db_conn()
    try:
        conn.execute(
            """
            UPDATE jobs
            SET status = COALESCE(?, status),
                progress = COALESCE(?, progress),
                stage = COALESCE(?, stage)
            WHERE job_id = ?;
            """,
            (status, progress, stage, job_id)
        )
        conn.commit()
    finally:
        conn.close()


def db_mark_job_failed(job_id: str, error_message: str) -> None:
    conn = db_conn()
    try:
        conn.execute(
            """
            UPDATE jobs
            SET status = 'failed',
                progress = 1.0,
                stage = 'failed',
                error_message = ?
            WHERE job_id = ?;
            """,
            (error_message, job_id)
        )
        conn.commit()
    finally:
        conn.close()


def db_mark_job_done(
    job_id: str,
    overlay_url: Optional[str],
    analysis_url: Optional[str],
    practice_plan_url: Optional[str],
    practice_plan_txt_url: Optional[str],
    lesson_plan_url: Optional[str],
    throws_detected: Optional[int],
) -> None:
    conn = db_conn()
    try:
        conn.execute(
            """
            UPDATE jobs
            SET status = 'done',
                progress = 1.0,
                stage = 'done',
                error_message = NULL,
                overlay_url = ?,
                analysis_url = ?,
                practice_plan_url = ?,
                practice_plan_txt_url = ?,
                lesson_plan_url = ?,
                throws_detected = ?
            WHERE job_id = ?;
            """,
            (overlay_url, analysis_url, practice_plan_url, practice_plan_txt_url, lesson_plan_url, throws_detected, job_id)
        )
        conn.commit()
    finally:
        conn.close()


def db_list_jobs_for_user(user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    conn = db_conn()
    try:
        rows = conn.execute(
            """
            SELECT
              job_id, user_id, created_at_unix, original_filename,
              status, progress, stage, error_message,
              overlay_url, analysis_url, practice_plan_url, practice_plan_txt_url, lesson_plan_url,
              throws_detected
            FROM jobs
            WHERE user_id = ?
            ORDER BY created_at_unix DESC
            LIMIT ?;
            """,
            (user_id, limit)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# -------------------------
# Job status files
# -------------------------
def _job_dir(job_id: str) -> Path:
    return RESULTS_DIR / job_id


def _safe_read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _status_path(job_id: str) -> Path:
    return _job_dir(job_id) / "status.json"


def write_status(job_id: str, payload: Dict[str, Any]) -> None:
    d = _job_dir(job_id)
    d.mkdir(parents=True, exist_ok=True)
    _status_path(job_id).write_text(json.dumps(payload, indent=2), encoding="utf-8")


def read_status(job_id: str) -> Dict[str, Any]:
    p = _status_path(job_id)
    if not p.exists():
        if _job_dir(job_id).exists():
            return {
                "job_id": job_id,
                "status": "queued",
                "progress": 0.0,
                "stage": "starting",
                "started_at_unix": None,
                "finished_at_unix": None,
                "error": None,
                "result": None,
            }
        return {"job_id": job_id, "status": "not_found"}
    return json.loads(p.read_text(encoding="utf-8"))


def _infer_txt_url(job_id: str) -> Optional[str]:
    p = _job_dir(job_id) / "combined" / "practice_plan.txt"
    if p.exists():
        return f"/results/{job_id}/combined/practice_plan.txt"
    return None


def _pick_overlay_url(job_id: str, view: str) -> Optional[str]:
    base = _job_dir(job_id) / view
    web = base / "overlay_release_web.mp4"
    full = base / "overlay_release.mp4"
    if web.exists():
        return f"/results/{job_id}/{view}/overlay_release_web.mp4"
    if full.exists():
        return f"/results/{job_id}/{view}/overlay_release.mp4"
    return None


# -------------------------
# Background worker
# -------------------------
def _run_single_view(job_id: str, view: str, upload_path: Path, model: str, no_ai: bool) -> None:
    outdir = _job_dir(job_id) / view
    outdir.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-u",
        str(RUN_ENGINE),
        "--input", str(upload_path),
        "--outdir", str(outdir),
        "--model", model,
    ]
    if no_ai:
        cmd.append("--no-ai")

    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{view} pipeline failed (exit {p.returncode}). STDERR tail: {(p.stderr or '')[-1200:]}")


def start_background_job(job_id: str, side_path: Optional[Path], front_path: Optional[Path], model: str, no_ai: bool) -> None:
    write_status(job_id, {
        "job_id": job_id,
        "status": "running",
        "progress": 0.01,
        "stage": "starting_worker",
        "started_at_unix": time.time(),
        "finished_at_unix": None,
        "error": None,
        "result": None,
    })
    db_update_job_status(job_id, status="running", progress=0.01, stage="starting_worker")

    try:
        # Transcode to smaller working files first (huge speed/reliability win)
        side_work = None
        front_work = None

        if side_path:
            db_update_job_status(job_id, status="running", progress=0.05, stage="preparing_side_video")
            side_work = UPLOADS_DIR / f"{job_id}_side_working.mp4"
            transcode_to_working_mp4(side_path, side_work)
            if DELETE_ORIGINAL_AFTER_TRANSCODE:
                try:
                    side_path.unlink()
                except Exception:
                    pass

        if front_path:
            db_update_job_status(job_id, status="running", progress=0.12, stage="preparing_front_video")
            front_work = UPLOADS_DIR / f"{job_id}_front_working.mp4"
            transcode_to_working_mp4(front_path, front_work)
            if DELETE_ORIGINAL_AFTER_TRANSCODE:
                try:
                    front_path.unlink()
                except Exception:
                    pass

        # 1) run pipelines per view using working files
        if side_work and side_work.exists():
            db_update_job_status(job_id, status="running", progress=0.20, stage="running_side")
            _run_single_view(job_id, "side", side_work, model, no_ai)

        if front_work and front_work.exists():
            db_update_job_status(job_id, status="running", progress=0.55, stage="running_front")
            _run_single_view(job_id, "front", front_work, model, no_ai)

        # 2) combine analyses
        combined_dir = _job_dir(job_id) / "combined"
        combined_dir.mkdir(parents=True, exist_ok=True)
        combined_analysis = combined_dir / "analysis.json"

        side_analysis = (_job_dir(job_id) / "side" / "analysis.json") if side_work else None
        front_analysis = (_job_dir(job_id) / "front" / "analysis.json") if front_work else None

        db_update_job_status(job_id, status="running", progress=0.78, stage="combining_views")

        cmd_combine = [sys.executable, "-u", str(COMBINE_VIEWS), "--out", str(combined_analysis)]
        if side_analysis and side_analysis.exists():
            cmd_combine += ["--side", str(side_analysis)]
        if front_analysis and front_analysis.exists():
            cmd_combine += ["--front", str(front_analysis)]

        p = subprocess.run(cmd_combine, cwd=str(ROOT), capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(f"combine_views failed. STDERR: {(p.stderr or '')[-1200:]}")

        # 3) build combined outputs
        db_update_job_status(job_id, status="running", progress=0.90, stage="building_combined_outputs")

        cmd_build = [
            sys.executable, "-u", str(BUILD_COMBINED),
            "--analysis", str(combined_analysis),
            "--outdir", str(combined_dir),
            "--model", model,
        ]
        if no_ai:
            cmd_build.append("--no-ai")

        p2 = subprocess.run(cmd_build, cwd=str(ROOT), capture_output=True, text=True)
        if p2.returncode != 0:
            raise RuntimeError(f"build_combined_outputs failed. STDERR: {(p2.stderr or '')[-1200:]}")

        # 4) overlays
        overlay_side_url = _pick_overlay_url(job_id, "side") if side_work else None
        overlay_front_url = _pick_overlay_url(job_id, "front") if front_work else None
        overlay_url = overlay_side_url or overlay_front_url

        # 5) combined objects
        combined_practice_plan_path = combined_dir / "practice_plan.json"
        combined_lesson_plan_path = combined_dir / "lesson_plan.json"

        practice_plan_obj = _safe_read_json(combined_practice_plan_path) if combined_practice_plan_path.exists() else None
        lesson_plan_obj = _safe_read_json(combined_lesson_plan_path) if combined_lesson_plan_path.exists() else None

        analysis_url = f"/results/{job_id}/combined/analysis.json"
        pdf_url = f"/results/{job_id}/combined/practice_plan.pdf"
        lesson_url = f"/results/{job_id}/combined/lesson_plan.json"
        txt_url = _infer_txt_url(job_id)

        combined_obj = _safe_read_json(combined_analysis) or {}
        summary = combined_obj.get("summary") or {}
        throws_detected = summary.get("throws_detected")

        result = {
            "overlay_url": overlay_url,
            "overlay_side_url": overlay_side_url,
            "overlay_front_url": overlay_front_url,
            "analysis_url": analysis_url,
            "lesson_plan_url": lesson_url,
            "practice_plan_pdf_url": pdf_url,
            "practice_plan_txt_url": txt_url,
            "practice_plan": practice_plan_obj,
            "lesson_plan": lesson_plan_obj,
            "analysis_summary": summary,
            "views": {"side": bool(side_work), "front": bool(front_work)},
        }

        write_status(job_id, {
            "job_id": job_id,
            "status": "done",
            "progress": 1.0,
            "stage": "done",
            "started_at_unix": read_status(job_id).get("started_at_unix"),
            "finished_at_unix": time.time(),
            "error": None,
            "result": result,
        })

        db_mark_job_done(
            job_id=job_id,
            overlay_url=overlay_url,
            analysis_url=analysis_url,
            practice_plan_url=pdf_url,
            practice_plan_txt_url=txt_url,
            lesson_plan_url=lesson_url,
            throws_detected=throws_detected if isinstance(throws_detected, int) else None,
        )

    except Exception as e:
        err_msg = f"{type(e).__name__}: {e}"
        db_mark_job_failed(job_id, err_msg)
        st = read_status(job_id)
        write_status(job_id, {
            "job_id": job_id,
            "status": "failed",
            "progress": 1.0,
            "stage": "failed",
            "started_at_unix": st.get("started_at_unix"),
            "finished_at_unix": time.time(),
            "error": {"message": err_msg},
            "result": None,
        })


# -------------------------
# API
# -------------------------
@app.get("/health")
def health():
    return {
        "ok": True,
        "storage_base": str(BASE_DIR),
        "persistent_disk": PERSIST_ROOT.exists(),
    }


@app.post("/analyze")
async def analyze(
    request: Request,
    side_video: Optional[UploadFile] = File(None),
    front_video: Optional[UploadFile] = File(None),
    user_id: str = Form("dev_user"),
    model: str = Query("gpt-5-mini"),
    no_ai: bool = Query(False),
):
    if (side_video is None or not side_video.filename) and (front_video is None or not front_video.filename):
        raise HTTPException(status_code=400, detail="Upload at least one video: side_video and/or front_video")

    job_id = uuid.uuid4().hex[:12]
    created_at = time.time()

    def _save_and_validate(upl: UploadFile, label: str) -> Tuple[Path, str]:
        suffix = Path(upl.filename).suffix.lower() if upl.filename else ""
        if not suffix:
            suffix = ".mov"
        upload_path = UPLOADS_DIR / f"{job_id}_{label}{suffix}"
        save_upload_with_limit(upl, upload_path, MAX_UPLOAD_BYTES)

        try:
            dur = get_video_duration_seconds(upload_path)
        except Exception as e:
            try:
                if upload_path.exists():
                    upload_path.unlink()
            except Exception:
                pass
            raise HTTPException(status_code=400, detail=f"Could not read {label} duration: {type(e).__name__}: {e}")

        if dur > MAX_VIDEO_SECONDS + 0.05:
            try:
                if upload_path.exists():
                    upload_path.unlink()
            except Exception:
                pass
            raise HTTPException(
                status_code=400,
                detail=f"{label} video too long ({dur:.1f}s). Max is {int(MAX_VIDEO_SECONDS)} seconds.",
            )

        return upload_path, suffix

    side_path = None
    front_path = None
    ext_used = ".mov"
    name_for_db = ""

    if side_video and side_video.filename:
        side_path, ext_used = _save_and_validate(side_video, "side")
        name_for_db = side_video.filename

    if front_video and front_video.filename:
        front_path, _ = _save_and_validate(front_video, "front")
        if not name_for_db:
            name_for_db = front_video.filename

    # Create job dir + immediate queued status
    _job_dir(job_id).mkdir(parents=True, exist_ok=True)
    write_status(job_id, {
        "job_id": job_id,
        "status": "queued",
        "progress": 0.0,
        "stage": "queued",
        "started_at_unix": None,
        "finished_at_unix": None,
        "error": None,
        "result": None,
    })

    db_insert_job(
        job_id=job_id,
        user_id=user_id,
        created_at_unix=created_at,
        original_filename=name_for_db or "",
        upload_ext=ext_used or ".mov",
        upload_path=str(side_path or front_path or ""),
    )

    t = threading.Thread(
        target=start_background_job,
        args=(job_id, side_path, front_path, model, no_ai),
        daemon=True,
    )
    t.start()

    return JSONResponse({
        "job_id": job_id,
        "status_url": f"/jobs/{job_id}",
        "message": "Thanks for uploading. Analysis started.",
    })


@app.get("/jobs/{job_id}")
def job(job_id: str):
    st = read_status(job_id)
    return JSONResponse(st)


@app.get("/users/{user_id}/jobs")
def list_jobs(user_id: str, limit: int = Query(50, ge=1, le=200)):
    jobs = db_list_jobs_for_user(user_id=user_id, limit=limit)
    return JSONResponse({
        "user_id": user_id,
        "count": len(jobs),
        "jobs": jobs,
    })

# Fallback: Run uvicorn if this file is executed directly
# (Useful if Render tries to run 'python app.py' instead of using Dockerfile CMD)
if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
     
