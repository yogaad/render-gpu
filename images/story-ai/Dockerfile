# Image ramping story-ai-editor untuk endpoint RunPod sendiri.
# story-ai merender frame dengan Python (Pillow + numpy) lalu encode libx264 lewat ffmpeg.
# Tidak butuh Node, Chromium, OpenCV, atau GPU encoder.
# Font emoji berwarna dipakai render.sh (fonts/NotoColorEmoji.ttf -> link ke sistem).
# Build: docker build -t ghcr.io/yogaad/render-gpu-story-ai:<sha> \
#          --build-arg BASE=ghcr.io/yogaad/render-gpu-base:<sha> images/story-ai
ARG BASE=ghcr.io/yogaad/render-gpu-base:latest
FROM ${BASE}

RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-color-emoji fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# sama dengan requirements.txt story-ai-editor, dikunci supaya hasil cloud = lokal
RUN pip install --no-cache-dir "pillow==11.3.0" "numpy==2.2.6"
