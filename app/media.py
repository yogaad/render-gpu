"""Path bahan job + validasi ffprobe.

Bahan tidak pernah disalin: token /f/{token} menyajikan file dari path aslinya.
Path yang boleh dipakai hanya di folder hasil pemetaan RG_PATH_MAP atau di
folder data render-gpu (bundel & unggahan)."""
import json
import subprocess
from pathlib import Path

from fastapi import HTTPException

from . import config


def to_container(path):
    p = str(path)
    for host, cont in config.PATH_MAP:
        if p == host or p.startswith(host + "/"):
            return Path(cont + p[len(host):])
    return Path(p)


def allowed(path):
    p = Path(path).resolve()
    roots = [Path(c) for _, c in config.PATH_MAP] + [config.DATA_DIR]
    return any(p == r.resolve() or r.resolve() in p.parents for r in roots)


def resolve_material(path):
    p = to_container(path)
    if not allowed(p):
        raise HTTPException(400, f"material_path di luar folder yang diizinkan: {path}")
    if not p.is_file():
        raise HTTPException(400, f"material_path tidak ada: {path}")
    return p


def to_xaccel(path):
    p = str(path)
    for cont, host in config.XACCEL_MAP:
        if p == cont or p.startswith(cont + "/"):
            return host + p[len(cont):]
    return None


_NEED = {"asr": "audio", "render": "video"}


def validate(path, kind):
    """Tolak (400) file yang bukan media valid untuk job asr/render, supaya
    tidak ada worker berbayar yang menyala untuk file rusak."""
    need = _NEED.get(kind)
    if not need:
        return
    try:
        r = subprocess.run([config.FFPROBE_BIN, "-v", "error",
                            "-show_entries", "stream=codec_type,codec_name",
                            "-show_entries", "format=duration", "-of", "json", str(path)],
                           capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise HTTPException(400, f"ffprobe gagal dijalankan: {type(e).__name__}")
    if r.returncode != 0:
        raise HTTPException(400, "file bukan media valid (ffprobe gagal)")
    info = json.loads(r.stdout or b"{}")
    try:
        dur = float((info.get("format") or {}).get("duration"))
    except (TypeError, ValueError):
        dur = 0.0
    if not dur > 0:
        raise HTTPException(400, "durasi media tidak valid")
    if not any(s.get("codec_type") == need and s.get("codec_name")
               for s in info.get("streams") or []):
        raise HTTPException(400, f"stream {need} tidak terbaca (job {kind})")
