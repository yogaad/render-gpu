"""Cek NVENC sekali per worker (dipakai handler dan ytclip_render)."""
import os
import subprocess

_nvenc = None


def nvenc_ok():
    """Cek sekali per worker apakah NVENC bisa dibuka.

    Di host RunPod multi-GPU dengan driver >=570 NVENC hanya jalan di kontainer
    yang kebagian GPU "utama" host (bug driver: OpenEncodeSessionEx failed:
    unsupported device). Jadi jangan anggap NVENC selalu ada; perintah bundel
    dapat RG_NVENC=1/0 dan RG_VCODEC (h264_nvenc atau libx264)."""
    global _nvenc
    if os.environ.get("RG_FAKE_GPU"):
        return os.environ.get("RG_FAKE_NVENC") == "1"
    if _nvenc is None:
        try:
            r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                "testsrc=d=0.2:s=256x144", "-c:v", "h264_nvenc",
                                "-f", "null", "-"], capture_output=True, timeout=30)
            _nvenc = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            _nvenc = False
    return _nvenc
