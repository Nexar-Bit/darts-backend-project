# Backend Project Analysis: Darts Analysis API

**Analysis Date:** 2026-01-18  
**Project:** Darts Analysis Backend  
**Location:** `backend/`  
**Version:** 0.8.0

---

## 📋 Executive Summary

A **FastAPI-based REST API** for analyzing darts throwing technique from video recordings. The system processes side and/or front-view videos, performs biomechanical analysis using computer vision and AI, and generates comprehensive practice/lesson plans.

**Key Metrics:**
- **Lines of Code:** ~771 lines (single file)
- **Dependencies:** 58 packages
- **API Endpoints:** 4
- **Database:** SQLite
- **Architecture:** Monolithic with background job processing

---

## 🏗️ Architecture Overview

### Project Structure

```
backend/
├── app.py              # Main FastAPI application (771 lines)
├── requirements.txt    # Python dependencies (58 packages)
└── Dockerfile          # Container configuration

Parent directory contains:
├── run_engine.py           # Video analysis pipeline
├── combine_views.py        # Combines side/front analyses
├── build_combined_outputs.py # Generates final outputs
└── schemas/                 # JSON schemas
```

### Architecture Pattern

**Type:** Monolithic FastAPI application with background job processing

**Components:**
1. **API Layer** - FastAPI REST endpoints
2. **Job Queue** - Threading-based background workers
3. **Storage Layer** - SQLite + File system
4. **Processing Pipeline** - External Python scripts via subprocess
5. **Static File Server** - FastAPI StaticFiles for results

---

## 🔧 Technology Stack

### Core Framework
- **FastAPI 0.128.0** - Modern async web framework
- **Python 3.11** - Runtime
- **Uvicorn 0.40.0** - ASGI server

### Video Processing
- **imageio-ffmpeg 0.6.0** - FFmpeg wrapper for video operations
- **opencv-python 4.12.0.88** - Computer vision library
- **opencv-contrib-python 4.12.0.88** - Extended OpenCV features
- **mediapipe 0.10.31** - Pose detection and tracking

### AI/ML
- **openai 2.15.0** - GPT integration for analysis
- **jax 0.8.2** & **jaxlib 0.8.2** - ML computations
- **numpy 2.2.6** - Numerical computing
- **scipy 1.17.0** - Scientific computing

### Data Storage
- **SQLite** - Job tracking and metadata
- **File System** - Video uploads and results storage

### Other Dependencies
- **python-dotenv 1.2.1** - Environment variable management
- **reportlab 4.4.9** - PDF generation
- **matplotlib 3.10.8** - Visualization
- **pydantic 2.12.5** - Data validation

---

## 📊 Code Analysis

### File Structure: `app.py` (771 lines)

#### **Imports & Setup** (Lines 1-60)
- Standard library imports
- FastAPI and middleware
- Environment configuration
- Path management for storage

#### **Application Initialization** (Lines 62-98)
- Lifespan handler (modern FastAPI pattern)
- CORS configuration (environment-aware)
- Static file mounting

#### **Helper Functions** (Lines 100-226)
- Video duration parsing
- Upload validation
- Video transcoding (720p @ 30fps)

#### **Database Layer** (Lines 228-400)
- SQLite connection management
- Job CRUD operations
- Schema migration support

#### **Job Management** (Lines 402-462)
- Status file management
- Result URL generation

#### **Background Processing** (Lines 464-640)
- Single view analysis
- Multi-view combination
- Output generation

#### **API Endpoints** (Lines 642-762)
- `GET /health` - Health check
- `POST /analyze` - Video upload & analysis
- `GET /jobs/{job_id}` - Job status
- `GET /users/{user_id}/jobs` - User job list

#### **Fallback Execution** (Lines 764-771)
- Direct execution support for deployment

---

## 🔍 Detailed Component Analysis

### 1. API Endpoints

#### `GET /health`
- **Purpose:** Health check and storage verification
- **Returns:** Storage status, persistent disk availability
- **Use Case:** Deployment monitoring, load balancer checks

#### `POST /analyze`
- **Purpose:** Upload videos and start analysis
- **Parameters:**
  - `side_video` (optional): Side-view video file
  - `front_video` (optional): Front-view video file
  - `user_id` (form): User identifier (default: "dev_user")
  - `model` (query): OpenAI model (default: "gpt-5-mini")
  - `no_ai` (query): Disable AI analysis (default: False)
- **Validation:**
  - File size: Max 400MB
  - Duration: Max 70 seconds
  - At least one video required
- **Response:** Job ID and status URL

#### `GET /jobs/{job_id}`
- **Purpose:** Get job status and results
- **Returns:** Complete job status with progress, stage, results

#### `GET /users/{user_id}/jobs`
- **Purpose:** List user's analysis jobs
- **Parameters:** `limit` (1-200, default: 50)
- **Returns:** List of jobs sorted by creation date

### 2. Database Schema

**Table: `jobs`**
```sql
- job_id (TEXT PRIMARY KEY)
- user_id (TEXT NOT NULL)
- created_at_unix (REAL NOT NULL)
- original_filename (TEXT)
- upload_ext (TEXT)
- upload_path (TEXT)
- status (TEXT NOT NULL)  -- queued/running/done/failed
- progress (REAL)  -- 0.0 to 1.0
- stage (TEXT)  -- Current processing stage
- error_message (TEXT)
- overlay_url (TEXT)
- analysis_url (TEXT)
- practice_plan_url (TEXT)
- practice_plan_txt_url (TEXT)
- lesson_plan_url (TEXT)
- throws_detected (INTEGER)
```

**Index:** `idx_jobs_user_created` on `(user_id, created_at_unix DESC)`

### 3. Processing Pipeline

**Workflow:**
1. **Upload & Validation** (0%)
   - Save uploaded videos
   - Validate size and duration
   
2. **Transcoding** (5-12%)
   - Convert to 720p @ 30fps
   - Optimize for analysis
   
3. **Side View Analysis** (20%)
   - Run `run_engine.py` for side view
   - Generate analysis JSON
   
4. **Front View Analysis** (55%)
   - Run `run_engine.py` for front view
   - Generate analysis JSON
   
5. **Combine Views** (78%)
   - Run `combine_views.py`
   - Merge analyses
   
6. **Build Outputs** (90%)
   - Run `build_combined_outputs.py`
   - Generate PDFs, JSON, overlays
   
7. **Complete** (100%)
   - Store result URLs
   - Mark job as done

### 4. Storage Strategy

**Local Development:**
- Uses project root directory
- Creates `uploads/` and `results/` folders

**Production (Render.com):**
- Uses persistent disk at `/data`
- Falls back to project root if disk unavailable
- Database: `engine.db` in base directory

**File Organization:**
```
BASE_DIR/
├── uploads/
│   └── {job_id}_{view}.{ext}
├── results/
│   └── {job_id}/
│       ├── side/
│       ├── front/
│       └── combined/
└── engine.db
```

---

## ✅ Strengths

1. **Modern FastAPI Patterns**
   - Uses lifespan handlers (not deprecated `on_event`)
   - Proper async/await usage
   - Type hints throughout

2. **Error Handling**
   - Try/except blocks with cleanup
   - HTTPException for API errors
   - File cleanup on errors

3. **Resource Optimization**
   - Video transcoding reduces processing time
   - Configurable deletion of originals
   - Chunked file uploads (1MB chunks)

4. **Flexible Configuration**
   - Environment variable support
   - CORS configurable via env
   - Storage path configurable

5. **Progress Tracking**
   - Detailed stage information
   - Progress percentage (0.0-1.0)
   - Status files + database

6. **Deployment Ready**
   - Dockerfile included
   - Render.com configuration
   - Health check endpoint

---

## ⚠️ Issues & Concerns

### Critical Issues

1. **No Authentication/Authorization**
   - `user_id` is a form parameter (easily spoofed)
   - No API keys or tokens
   - **Risk:** Unauthorized access, data leakage

2. **Threading Limitations**
   - Single-threaded background jobs
   - No job queue system (Celery, RQ, etc.)
   - **Risk:** Jobs lost on server restart, no retry mechanism

3. **SQLite for Production**
   - Not ideal for concurrent writes
   - No connection pooling
   - **Risk:** Database locks, poor performance under load

4. **No Rate Limiting**
   - Unlimited uploads per user
   - **Risk:** Resource exhaustion, DoS vulnerability

### Medium Priority Issues

5. **File Cleanup**
   - No automatic cleanup of old files
   - **Risk:** Disk space exhaustion

6. **Error Recovery**
   - Jobs marked as failed, no retry
   - **Risk:** Lost work on transient errors

7. **Model Parameter**
   - Defaults to "gpt-5-mini" (may not exist)
   - No validation of model name
   - **Risk:** Runtime errors

8. **CORS Security**
   - `allow_credentials=False` but allows all methods/headers
   - **Risk:** Potential CORS misconfiguration

### Code Quality Issues

9. **Duplicate Import**
   - `import os` appears twice (lines 9, 14)
   - Minor cleanup needed

10. **Large Single File**
    - 771 lines in one file
    - Could benefit from modularization

11. **Hardcoded Values**
    - Some magic numbers (400MB, 70s, 720p)
    - Could be environment variables

12. **No Logging**
    - Uses `print()` statements
    - No structured logging
    - **Risk:** Difficult debugging in production

---

## 🔒 Security Analysis

### Current Security Measures
- ✅ File size limits (400MB)
- ✅ Video duration limits (70s)
- ✅ Input validation
- ✅ Error message sanitization

### Security Gaps

1. **Authentication: None**
   - Anyone can upload videos
   - No user verification

2. **Authorization: None**
   - Users can access any job_id
   - No ownership verification

3. **Input Validation: Partial**
   - File type not strictly validated
   - Filename not sanitized
   - No virus scanning

4. **Secrets Management: Basic**
   - Uses environment variables (good)
   - But no secret rotation

5. **SQL Injection: Protected**
   - Uses parameterized queries (good)

6. **File Upload: Vulnerable**
   - No file type validation
   - No virus scanning
   - Path traversal possible in filenames

---

## 📈 Performance Analysis

### Bottlenecks

1. **Video Processing**
   - CPU-intensive transcoding
   - Memory-intensive analysis
   - **Impact:** High resource usage

2. **Synchronous Subprocess Calls**
   - Blocks thread during processing
   - **Impact:** Reduced concurrency

3. **File I/O**
   - Large video files
   - Multiple read/write operations
   - **Impact:** Disk I/O pressure

### Optimization Opportunities

1. **Async Processing**
   - Use Celery or similar
   - Queue-based job processing

2. **Caching**
   - Cache analysis results
   - Cache user job lists

3. **CDN for Results**
   - Serve static files from CDN
   - Reduce server load

4. **Database Optimization**
   - Connection pooling
   - Consider PostgreSQL for production

---

## 🚀 Deployment Analysis

### Docker Configuration
- ✅ Python 3.11 base image
- ✅ System dependencies included
- ✅ Proper layer caching
- ✅ Environment variable support

### Render.com Readiness
- ✅ `render.yaml` configured
- ✅ Persistent disk support
- ✅ Health check endpoint
- ✅ Environment variable configuration

### Missing for Production

1. **Monitoring**
   - No metrics collection
   - No error tracking (Sentry, etc.)

2. **Logging**
   - No structured logging
   - No log aggregation

3. **Backup Strategy**
   - No database backups
   - No file backup strategy

4. **Scaling**
   - Single instance only
   - No horizontal scaling support

---

## 📝 Recommendations

### Immediate (High Priority)

1. **Add Authentication**
   - Implement JWT or OAuth
   - Verify user ownership of jobs

2. **Implement Job Queue**
   - Replace threading with Celery/RQ
   - Add retry mechanism

3. **Add Rate Limiting**
   - Limit uploads per user/time
   - Prevent abuse

4. **File Cleanup**
   - Implement retention policy
   - Auto-delete old files

### Short Term (Medium Priority)

5. **Modularize Code**
   - Split into modules (routes, services, models)
   - Improve maintainability

6. **Add Logging**
   - Replace `print()` with proper logging
   - Structured logging (JSON)

7. **Input Validation**
   - Validate file types
   - Sanitize filenames
   - Add virus scanning

8. **Database Migration**
   - Use Alembic for schema changes
   - Version control migrations

### Long Term (Low Priority)

9. **Monitoring & Observability**
   - Add Prometheus metrics
   - Error tracking (Sentry)
   - APM (Application Performance Monitoring)

10. **Testing**
    - Unit tests
    - Integration tests
    - Load testing

11. **Documentation**
    - API documentation (OpenAPI/Swagger)
    - Architecture diagrams
    - Deployment guides

12. **CI/CD**
    - Automated testing
    - Automated deployment
    - Security scanning

---

## 📊 Code Metrics

| Metric | Value |
|--------|-------|
| Total Lines | 771 |
| Functions | 31 |
| API Endpoints | 4 |
| Database Tables | 1 |
| Dependencies | 58 |
| Test Coverage | 0% |
| Documentation | Minimal |

---

## 🎯 Conclusion

**Overall Assessment:** **Good foundation, needs production hardening**

The backend is well-structured with modern FastAPI patterns and good error handling. However, it lacks critical production features like authentication, proper job queuing, and monitoring. The codebase is maintainable but would benefit from modularization as it grows.

**Production Readiness:** ⚠️ **Not Ready** (needs security & scalability improvements)

**Recommendation:** Address authentication, job queuing, and monitoring before production deployment.

---

## 📚 Additional Notes

- The project uses external scripts (`run_engine.py`, `combine_views.py`, `build_combined_outputs.py`) which are not in the backend folder
- The system is designed for Render.com deployment with persistent disk support
- CORS is configured for localhost:3000 (likely React frontend)
- The system supports both side and front video views for comprehensive analysis
