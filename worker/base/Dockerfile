# Image dasar RAMPING untuk worker render-gpu per project.
# Isi: Python 3.12 slim + SDK runpod + ffmpeg/ffprobe statis + handler render-gpu.
# Tanpa Node, Chromium, Pillow, OpenCV: tiap project menambah sendiri yang ia perlukan
# di Dockerfile-nya (FROM ghcr.io/yogaad/render-gpu-base:<tag>), jadi image tiap project
# hanya berisi yang dipakai dan cold start RunPod lebih cepat.
# Data berat (video sumber, font besar, model) jangan dibake: kirim di bundel job atau
# unduh di perintah job saat dibutuhkan.
# Build dari root repo: docker build -f worker/base/Dockerfile worker
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility,video \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl xz-utils \
    && rm -rf /var/lib/apt/lists/*

# ffmpeg statis yang sama dengan image umum (hasil encode sama di semua image)
ARG FFMPEG_URL=https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-linux64-gpl-8.1.tar.xz
RUN curl -fsSL "$FFMPEG_URL" -o /tmp/ffmpeg.tar.xz \
    && tar -xJf /tmp/ffmpeg.tar.xz -C /tmp \
    && cp /tmp/ffmpeg-*/bin/ffmpeg /tmp/ffmpeg-*/bin/ffprobe /usr/local/bin/ \
    && rm -rf /tmp/ffmpeg* \
    && ffmpeg -hide_banner -version | head -1

RUN pip install --no-cache-dir "runpod>=1.7,<3"

COPY handler.py ytclip_render.py asr.py nvenc.py /worker/
WORKDIR /worker
CMD ["python3", "-u", "/worker/handler.py"]
