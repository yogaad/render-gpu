"""Konfigurasi render-gpu. Semua lewat env (lihat config.env.example)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _env(name, default):
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def _pairs(raw):
    """'a=b,c=d' -> [(a, b), (c, d)]"""
    out = []
    for item in raw.split(","):
        if "=" in item:
            a, b = item.split("=", 1)
            out.append((a.strip().rstrip("/"), b.strip().rstrip("/")))
    return out


APP_VERSION = _env("APP_VERSION", None)
APP_DEPLOYED_AT = _env("APP_DEPLOYED_AT", None)

PORT = int(_env("RG_PORT", "47210"))
DATA_DIR = Path(_env("RG_DATA_DIR", str(BASE_DIR / "data")))
JOBS_DIR = DATA_DIR / "jobs"                      # bundel & unggahan masuk
RESULTS_DIR = Path(_env("RG_RESULTS_DIR", str(DATA_DIR / "results")))
DB_PATH = Path(_env("RG_DB", str(DATA_DIR / "render.db")))

# RunPod Serverless
RUNPOD_BACKEND = _env("RG_RUNPOD_BACKEND", "rest")   # rest | mock
RUNPOD_API_KEY = _env("RUNPOD_API_KEY", "")
ENDPOINT_ID = _env("RG_ENDPOINT_ID", "")
# Endpoint per project, "app=endpoint_id,...". Tiap endpoint memakai image project itu
# sendiri (image ramping, cold start lebih cepat). Project yang tidak tercantum memakai
# RG_ENDPOINT_ID (image umum).
ENDPOINTS = {a: e for a, e in _pairs(_env("RG_ENDPOINTS", ""))}


# Endpoint CPU (render yang digambar di CPU, mis. orbquoted/story-ai): "app=endpoint_id,...",
# plus RG_CPU_ENDPOINT_ID sebagai endpoint CPU umum. Saklar "GPU / CPU only" per project di
# dashboard memilih endpoint mana yang dipakai; tanpa endpoint CPU, project selalu ke GPU.
CPU_ENDPOINT_ID = _env("RG_CPU_ENDPOINT_ID", "")
CPU_ENDPOINTS = {a: e for a, e in _pairs(_env("RG_CPU_ENDPOINTS", ""))}
# Tarif worker CPU ($/jam). Default: CPU 5 GHz 8 vCPU ($0.0001222/detik).
CPU_RATE_USD_HR = float(_env("RG_CPU_RATE_USD_HR", "0.44"))


def cpu_endpoint_for(app):
    return CPU_ENDPOINTS.get(app) or CPU_ENDPOINT_ID


def is_cpu_endpoint(endpoint_id):
    return bool(endpoint_id) and (endpoint_id == CPU_ENDPOINT_ID
                                  or endpoint_id in CPU_ENDPOINTS.values())


def endpoint_for(app, cpu=False):
    if cpu and cpu_endpoint_for(app):
        return cpu_endpoint_for(app)
    return ENDPOINTS.get(app) or ENDPOINT_ID
# Tarif tertinggi di endpoint ($/jam, RTX 4090). Dipakai untuk batas biaya
# per job, estimasi job antre, dan GPU yang tidak ada di RG_GPU_RATES.
GPU_RATE_USD_HR = float(_env("RG_GPU_RATE_USD_HR", "1.34"))
# Tarif per GPU, format "nama=tarif,...". Nama dicocokkan sebagian (huruf kecil).
GPU_RATES = {}
for _item in _env("RG_GPU_RATES", "RTX 4090=1.34,A40=1.22,RTX A6000=1.22,"
                  "RTX 3090=0.75,L4=0.75,RTX A5000=0.75,"
                  "RTX 4000 Ada=0.58,RTX A4500=0.58,RTX A4000=0.58").split(","):
    if "=" in _item:
        _name, _rate = _item.split("=", 1)
        GPU_RATES[_name.strip()] = float(_rate)
# GPU murah (tier 16 GB dan 24 GB). Endpoint memakai worker priority
# "Availability" (GPU yang kosong dulu); job yang kebagian GPU di luar daftar ini
# (4090, A40, A6000) ditandai "fallback" di dashboard karena tarifnya lebih mahal.
GPU_PRIORITY = [g.strip() for g in _env(
    "RG_GPU_PRIORITY", "RTX 3090,L4,RTX A5000,RTX 4000 Ada,RTX A4500,RTX A4000").split(",")
    if g.strip()]
# Project baru (pertama kali tanya saklar) langsung pakai cloud untuk job pertamanya,
# lalu saklar mati sendiri setelah job itu selesai. 0 = project baru mulai dengan saklar mati.
NEW_PROJECT_CLOUD = _env("RG_NEW_PROJECT_CLOUD", "1") == "1"
# Job yang antre lebih lama dari ini dihitung sebagai periode "down" (GPU tidak kebagian).
DOWN_DELAY_S = float(_env("RG_DOWN_DELAY_S", "600"))
IDLE_TIMEOUT_S = float(_env("RG_IDLE_TIMEOUT_S", "5"))

# Alamat yang dipakai worker RunPod untuk menarik bahan & mengunggah hasil
# (/f/{token}). Harus bisa dijangkau dari internet, mis. lewat nginx.
PUBLIC_BASE = _env("RG_PUBLIC_BASE", f"http://127.0.0.1:{PORT}/f").rstrip("/")

# Batas biaya
MAX_JOB_USD = float(_env("RG_MAX_JOB_USD", "0.50"))
MAX_DAY_USD = float(_env("RG_MAX_DAY_USD", "1.00"))
# Job yang dikirim ke RunPod sekaligus. Sisanya menunggu di antrean server
# supaya batas harian tetap bisa ditegakkan sebelum job dikirim.
MAX_IN_FLIGHT = int(_env("RG_MAX_IN_FLIGHT", "2"))
POLL_SECONDS = float(_env("RG_POLL_SECONDS", "3"))

# Token kunci opsional untuk POST /jobs* dan transkripsi.
API_KEY = _env("RG_API_KEY", "")
# Password pengaturan dashboard publik (saklar cloud, batal/ulangi job). Kosong =
# pengaturan tidak bisa dibuka dari domain publik; dashboard tetap bisa dilihat.
ADMIN_PASSWORD = _env("RG_ADMIN_PASSWORD", "")
ADMIN_SESSION_S = float(_env("RG_ADMIN_SESSION_S", str(8 * 3600)))
ADMIN_MAX_TRIES = int(_env("RG_ADMIN_MAX_TRIES", "5"))
ADMIN_LOCK_S = float(_env("RG_ADMIN_LOCK_S", "300"))
# Transkripsi Whisper butuh image worker yang dibangun dengan WITH_WHISPER=1.
ASR_ENABLED = _env("RG_ASR_ENABLED", "0") == "1"
TRANSCRIBE_WAIT_TIMEOUT = int(_env("RG_TRANSCRIBE_WAIT_TIMEOUT", "1150"))

# Pemetaan path host -> path di dalam container, mis. volume ytclip yang
# di-mount read-only. Bahan job hanya boleh berasal dari folder ini atau
# folder data render-gpu sendiri.
PATH_MAP = _pairs(_env("RG_PATH_MAP", "/opt/ytclip-v2/data=/ytclip-data"))
# Penyajian /f/{token}: python (FileResponse) | xaccel (nginx X-Accel-Redirect)
DOWNLOAD_MODE = _env("RG_DOWNLOAD_MODE", "python")
XACCEL_PREFIX = _env("RG_XACCEL_PREFIX", "/__rg_internal")
# Untuk xaccel: path container -> path host yang dibaca nginx.
XACCEL_MAP = _pairs(_env("RG_XACCEL_MAP", ""))

TOKEN_TTL_SECONDS = int(_env("RG_TOKEN_TTL_SECONDS", str(3 * 3600)))
KEEP_DAYS = float(_env("RG_KEEP_DAYS", "7"))      # umur bundel & hasil sebelum dihapus
FFPROBE_BIN = _env("RG_FFPROBE_BIN", "ffprobe")

for _d in (DATA_DIR, JOBS_DIR, RESULTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
