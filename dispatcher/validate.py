"""Validasi media SEBELUM pod dibuat (perintah mas 2026-12-06 11:01).

Latar: tes manual x-app sempat mem-boot pod untuk file /etc/hostname —
pod terlanjur nyala baru ketahuan filenya bukan audio di dalam pod.
Sekarang semua jalur masuk media (endpoint ASR sinkron + POST /jobs)
memeriksa berkas dengan ffprobe DI SERVER (kontainer dispatcher) lebih
dulu: media valid, durasi > 0, codec stream yang dibutuhkan terbaca.
Gagal -> HTTP 400, pod TIDAK dibuat, job TIDAK masuk antrean.

ffprobe membaca file di tempatnya (tanpa penyalinan — sesuai aturan
tanpa-copy mas). Timeout dibatasi; ffprobe yang gagal/hang dianggap
penolakan, BUKAN kelolosan.
"""
import json
import subprocess

from fastapi import HTTPException

from . import config

# Stream yang wajib terbaca per jenis job.
_WAJIB = {"asr": "audio", "render": "video"}


def _probe(path):
    """Jalankan ffprobe; kembalikan dict hasil parse. Gagal -> HTTPException 400."""
    try:
        r = subprocess.run(
            [config.FFPROBE_BIN, "-v", "error",
             "-show_entries", "stream=codec_type,codec_name",
             "-show_entries", "format=duration",
             "-of", "json", str(path)],
            capture_output=True, timeout=config.FFPROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise HTTPException(
            400, f"validasi media timeout (ffprobe > {config.FFPROBE_TIMEOUT_S:.0f} dtk): {path}")
    except OSError as e:
        raise HTTPException(400, f"ffprobe tidak dapat dijalankan: {e}")
    if r.returncode != 0:
        detail = (r.stderr or b"").decode(errors="replace").strip().splitlines()
        raise HTTPException(
            400, "file bukan media valid (ffprobe gagal)"
                 + (f": {detail[-1]}" if detail else ""))
    try:
        return json.loads(r.stdout.decode(errors="replace") or "{}")
    except ValueError:
        raise HTTPException(400, "hasil ffprobe tidak terbaca; file ditolak")


def validate_media(path, kind):
    """Tolak (400) bila `path` bukan media valid untuk job `kind`.

    Aturan: ffprobe sukses, format.duration > 0, dan ada stream dengan
    codec terbaca — audio untuk kind asr, video untuk kind render.
    Mengembalikan dict info ringkas {duration, streams} bila lolos.
    """
    info = _probe(path)
    try:
        duration = float((info.get("format") or {}).get("duration"))
    except (TypeError, ValueError):
        duration = 0.0
    if not duration > 0:
        raise HTTPException(400, f"durasi media tidak valid (harus > 0): {path}")
    streams = info.get("streams") or []
    wajib = _WAJIB.get(kind, "audio")
    cocok = [s for s in streams
             if s.get("codec_type") == wajib and s.get("codec_name")]
    if not cocok:
        raise HTTPException(
            400, f"stream {wajib} tidak terbaca pada media (untuk job {kind}): {path}")
    return {"duration": duration,
            "streams": [f"{s.get('codec_type')}:{s.get('codec_name')}" for s in streams]}
