"""Pembangkit media ASLI mungil untuk tes (validasi ffprobe butuh berkas
media sungguhan — byte plasebo seperti b"fLaC-mock" kini memang ditolak
dispatcher, sesuai perintah mas 2026-12-06 11:01).

Bytes di-cache per varian; varian berbeda = frekuensi sine berbeda =
bytes berbeda (penting untuk tes dedupe endpoint sinkron: bytes+params
identik akan menempel ke job cache tes lain).
"""
import os
import subprocess
import tempfile

_cache = {}


def _gen(args, suffix):
    fd, name = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args, name],
                       check=True, capture_output=True, timeout=30)
        with open(name, "rb") as f:
            return f.read()
    finally:
        os.unlink(name)


def audio_bytes(variant=0):
    """FLAC 0,6 dtk nada sine; frekuensi unik per varian."""
    key = ("audio", variant)
    if key not in _cache:
        freq = 400 + variant * 37
        _cache[key] = _gen(["-f", "lavfi", "-i",
                            f"sine=frequency={freq}:duration=0.6",
                            "-c:a", "flac"], ".flac")
    return _cache[key]


def av_bytes():
    """MP4 0,6 dtk testsrc + sine (stream video DAN audio terbaca)."""
    if "av" not in _cache:
        _cache["av"] = _gen(
            ["-f", "lavfi", "-i", "testsrc=duration=0.6:size=64x64:rate=10",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=0.6",
             "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "aac"], ".mp4")
    return _cache["av"]
