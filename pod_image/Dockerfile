# Image worker pod render-gpu — semua dependensi + model Whisper SUDAH di dalam image.
# Pod tidak install / tidak unduh apa pun saat jalan (waktu boot pod = uang).
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib:/usr/local/lib/python3.12/site-packages/nvidia/cuda_runtime/lib \
    HF_HUB_OFFLINE=1

RUN apt-get update && apt-get install -y --no-install-recommends \
      openssh-server fonts-dejavu-core curl ca-certificates xz-utils \
    && rm -rf /var/lib/apt/lists/*

# ffmpeg static (build resmi johnvansickle, termasuk encoder h264_nvenc;
# libnvidia-encode.so.1 tetap berasal dari driver host saat runtime — dispatcher mem-probe-nya)
RUN curl -fsSL https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz \
      | tar -xJ -C /tmp \
    && cp /tmp/ffmpeg-*-amd64-static/ffmpeg /tmp/ffmpeg-*-amd64-static/ffprobe /usr/local/bin/ \
    && rm -rf /tmp/ffmpeg-*

RUN pip install --no-cache-dir \
      "faster-whisper>=1.0,<2" nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-runtime-cu12

# Model Whisper large-v3-turbo dibake ke image (±1,6 GB) — bukan unduh saat pod jalan
RUN python3 -c "from huggingface_hub import snapshot_download; \
snapshot_download('mobiuslabsgmbh/faster-whisper-large-v3-turbo', \
local_dir='/opt/models/whisper-large-v3-turbo')"

COPY pod_worker.py /opt/worker/pod_worker.py
COPY entrypoint.sh /entrypoint.sh
RUN mkdir -p /run/sshd /root/.ssh && chmod +x /entrypoint.sh

EXPOSE 22
CMD ["/entrypoint.sh"]
