FROM python:3.11-slim

# System packages needed by OpenCV/MediaPipe + ffmpeg tools
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libgl1 \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy backend requirements first (better caching)
COPY backend/requirements.txt /app/backend/requirements.txt

RUN pip install --no-cache-dir -r /app/backend/requirements.txt

# Copy the rest of your project (backend + engine scripts)
COPY . /app

# Render sets $PORT automatically; locally we default to 8000
ENV PORT=8000

# Start FastAPI
CMD ["bash", "-lc", "uvicorn backend.app:app --host 0.0.0.0 --port ${PORT}"]
