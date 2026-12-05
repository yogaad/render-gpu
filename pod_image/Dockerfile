# Image worker pod render-gpu — semua dependensi + model Whisper SUDAH di dalam image.
# Pod tidak install / tidak unduh apa pun saat jalan (waktu boot pod = uang).
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib:/usr/local/lib/python3.12/site-packages/nvidia/cuda_runtime/lib

RUN apt-get update && apt-get install -y --no-install-recommends \
      openssh-server fonts-dejavu-core ffmpeg curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# ffmpeg dari apt Debian bookworm — TERVERIFIKASI memuat h264_nvenc/hevc_nvenc.
# (Build static johnvansickle 7.0.2 terverifikasi TIDAK punya encoder NVENC sama
# sekali — jangan pakai.) libnvidia-encode.so.1 berasal dari driver host saat
# runtime; dispatcher tetap mem-probe encode nyata sebelum kerja.

# faster-whisper + huggingface_hub terinstall SEBELUM unduh model (syarat
# download_model di langkah berikutnya).
# av DIPIN ke 13.1.0: faster-whisper 1.2.1 memakai av.open(metadata_errors=)
# yang hanya ada di PyAV 12-13; av>=14 menghapusnya dan worker crash di
# decode_audio (terverifikasi 2026-12-06, av 19 vs av 13.1.0).
RUN pip install --no-cache-dir \
      "faster-whisper>=1.0,<2" "av==13.1.0" numpy huggingface_hub nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-runtime-cu12

# Model Whisper large-v3-turbo dibake ke image (±1,6 GB) — bukan unduh saat pod
# jalan. Unduh memakai downloader faster-whisper sendiri. Cara lama
# (snapshot_download mentah dari huggingface_hub) GAGAL di CI: exit code 1.
RUN python3 -c "from faster_whisper import download_model; download_model('large-v3-turbo', output_dir='/opt/models/whisper-large-v3-turbo')"

# Runtime pod offline terhadap HF hub: model sudah dibake, jangan pernah unduh.
# ENV ini SENGAJA dipasang SETELAH langkah unduh — HF_HUB_OFFLINE=1 yang aktif
# saat build akan menggagalkan unduhan model di atas.
ENV HF_HUB_OFFLINE=1

COPY pod_worker.py uploader.py watchdog.sh /opt/worker/
COPY entrypoint.sh /entrypoint.sh
RUN mkdir -p /run/sshd /root/.ssh && chmod +x /entrypoint.sh /opt/worker/watchdog.sh

EXPOSE 22
CMD ["/entrypoint.sh"]
