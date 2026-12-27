FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install ffmpeg for HLS transcoding/remuxing and curl for healthchecks
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg curl && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tgstream/ ./tgstream/

# Ensure runtime directories exist
RUN mkdir -p session playlist hls

EXPOSE 8080

CMD ["python", "-m", "tgstream"]
