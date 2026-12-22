# Image worker RunPod Serverless render-gpu: satu image umum untuk semua project.
# Isi: Python 3.12 + SDK runpod + Pillow/numpy, Node 22, Chromium headless (Remotion/HyperFrames),
# ffmpeg 8.1 statis BtbN (header NVENC terbaru). Driver NVENC datang dari host. Catatan: di host
# multi-GPU dengan driver >=570, NVENC bisa ditolak ("unsupported device") karena bug driver;
# handler mengecek sekali per worker dan memberi RG_VCODEC (h264_nvenc atau libx264).
# Whisper opsional: docker build --build-arg WITH_WHISPER=1 (image +±3 GB).
FROM node:22-bookworm-slim AS node

FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility,video \
    CHROME_PATH=/usr/bin/chromium \
    PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium \
    PUPPETEER_SKIP_DOWNLOAD=1

RUN apt-get update && apt-get install -y --no-install-recommends \
      chromium fonts-dejavu-core fonts-noto-color-emoji ca-certificates \
      git curl xz-utils \
    && rm -rf /var/lib/apt/lists/*

ARG FFMPEG_URL=https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-linux64-gpl-8.1.tar.xz
RUN curl -fsSL "$FFMPEG_URL" -o /tmp/ffmpeg.tar.xz \
    && tar -xJf /tmp/ffmpeg.tar.xz -C /tmp \
    && cp /tmp/ffmpeg-*/bin/ffmpeg /tmp/ffmpeg-*/bin/ffprobe /usr/local/bin/ \
    && rm -rf /tmp/ffmpeg* \
    && ffmpeg -hide_banner -encoders | grep -q h264_nvenc

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && node --version && npm --version

# pillow + numpy: project yang merender frame dengan Python (mis. story-ai-editor)
RUN pip install --no-cache-dir "runpod>=1.7,<3" "pillow==11.3.0" "numpy==2.2.6" "opencv-python-headless==4.12.0.88"

# Bake dependensi project: hyperframes (mystery 0.10.41, affiliate 0.10.8 + gsap)
# supaya job cloud tidak npm install dari nol tiap pod.
RUN mkdir -p /opt/rg-deps/mystery /opt/rg-deps/affiliate \
    && cd /opt/rg-deps/mystery && npm install --no-save --no-audit --no-fund --loglevel=error hyperframes@0.10.41 \
    && cd /opt/rg-deps/affiliate && npm install --no-save --no-audit --no-fund --loglevel=error hyperframes@0.10.8 gsap@3.15.0 \
    && npm cache clean --force

ARG WITH_WHISPER=0
# av dipin 13.1.0: faster-whisper 1.x memakai API PyAV yang hilang di av>=14.
RUN if [ "$WITH_WHISPER" = "1" ]; then \
      pip install --no-cache-dir "faster-whisper>=1.0,<2" "av==13.1.0" numpy \
        nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-runtime-cu12 \
      && python3 -c "from faster_whisper import download_model; download_model('large-v3-turbo', output_dir='/opt/models/whisper-large-v3-turbo')"; \
    fi
ENV HF_HUB_OFFLINE=1

COPY handler.py ytclip_render.py asr.py nvenc.py /worker/
WORKDIR /worker
CMD ["python3", "-u", "/worker/handler.py"]
