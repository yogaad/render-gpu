"""Konfigurasi render-gpu dispatcher. Semua lewat env.

Di produksi env disuntik Docker Compose dari env file DI LUAR repo:
~/.config/render-gpu/dispatcher.env (berisi RUNPOD_API_KEY dkk)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
HOME = Path.home()


def _env(name, default):
    v = os.environ.get(name)
    return v if v not in (None, "") else default


HOST = _env("RG_HOST", "127.0.0.1")
PORT = int(_env("RG_PORT", "47210"))
DATA_DIR = Path(_env("RG_DATA_DIR", str(BASE_DIR / "data")))
JOBS_DIR = DATA_DIR / "jobs"          # folder job sementara (bahan unduhan/upload)
RESULTS_DIR = Path(_env("RG_RESULTS_DIR", str(DATA_DIR / "results")))  # hasil dari pod
DB_PATH = Path(_env("RG_DB", str(DATA_DIR / "queue.db")))
COST_LOG = Path(_env("RG_COST_LOG", str(HOME / "exort" / "render-log.jsonl")))

# Volume data ytclip sebagaimana terlihat DI DALAM container dispatcher
# (compose: /opt/ytclip-v2/data -> /ytclip-data, READ-ONLY). File bahan dari
# volume ini disajikan LANGSUNG dari path aslinya via token streaming — tidak
# pernah disalin ke folder job dan tidak pernah dihapus dispatcher
# (keputusan mas 2026-12-06; lihat dispatcher/materials.py).
YTCLIP_DATA_DIR = Path(_env("RG_YTCLIP_DATA_DIR", "/ytclip-data"))
# Awalan path di host yang padanannya YTCLIP_DATA_DIR (pemanggil di luar
# container bisa mengirim path host; dispatcher memetakannya sendiri).
YTCLIP_HOST_PREFIX = _env("RG_YTCLIP_HOST_PREFIX", "/opt/ytclip-v2/data")

# Backend RunPod: "rest" (asli) | "mock" (tes)
RUNPOD_BACKEND = _env("RG_RUNPOD_BACKEND", "rest")
# Executor pod: "ssh" (asli) | "mock" (tes)
EXECUTOR = _env("RG_EXECUTOR", "ssh")
# Transfer file: "scp" (sekarang) | "http" (tautan token via nginx /render-jobs/, menunggu persetujuan diff)
TRANSFER_MODE = _env("RG_TRANSFER_MODE", "scp")
# Base publik untuk tautan token (dipakai pod saat TRANSFER_MODE=http)
PUBLIC_BASE = _env("RG_PUBLIC_BASE", "https://imeijistudio.org/render-jobs")

POD_IMAGE = _env("RG_POD_IMAGE", "runpod/pytorch:2.4.0-py3.11-cuda12.4.1-devel-ubuntu22.04")
POD_BOOTSTRAP = _env("RG_POD_BOOTSTRAP", "0") == "1"  # hanya untuk image tanpa worker bawaan (tes)
POD_NAME_PREFIX = "render-gpu"
CONTAINER_DISK_GB = int(_env("RG_CONTAINER_DISK_GB", "20"))

# Kebijakan stok GPU (mas, 2026-12-06 03:06): kandidat dicoba BERURUTAN bila stok
# kosong. Job encode (render) wajib lolos probe NVENC di pod; job ASR murni
# tidak. Menunggu stok gratis (pod belum nyala) tapi total tunggu/retry dibatasi
# STOCK_BUDGET_SECONDS, lalu job jatuh ke fallback. Tarif = Community teramati
# 2026-12-06; tarif aktual dari respons API (costPerHr) menimpa nilai ini bila ada.
# Kandidat per jenis job (keputusan mas 2026-12-06 10:15): job ENCODE
# (render) TIDAK BOLEH memakai RTX 3090 sama sekali — NVENC gagal di 3 host
# 3090 Community semalam (libnvidia-encode tidak diekspos host). Dispatcher
# memang hanya membuat pod Community (runpod.py: cloud="COMMUNITY"), dan
# kebijakan ini ditulis per MODEL GPU sehingga 3090 Secure pun ikut tersisih
# dari render sampai mas memutuskan lain. Job ASR murni tetap boleh 3090
# (tidak butuh NVENC).
GPU_CANDIDATES_ASR = [
    ("NVIDIA RTX A5000", 0.16),
    ("NVIDIA RTX A4000", 0.16),
    ("NVIDIA RTX A4500", 0.20),
    ("NVIDIA RTX 4000 Ada Generation", 0.20),
    ("NVIDIA GeForce RTX 3090", 0.22),
]
GPU_CANDIDATES_ENCODE = [
    ("NVIDIA RTX A5000", 0.16),
    ("NVIDIA RTX A4000", 0.16),
    ("NVIDIA RTX A4500", 0.20),
    ("NVIDIA RTX 4000 Ada Generation", 0.20),
]
# Nama lama dipertahankan (= daftar ASR, paling lengkap) demi kompatibilitas.
GPU_CANDIDATES = GPU_CANDIDATES_ASR
GPU_PRIMARY = GPU_CANDIDATES[0][0]
GPU_PRIMARY_RATE = GPU_CANDIDATES[0][1]
# Model job resmi (mas, 2026-12-06): hanya "asr" (bahan AUDIO saja, pod hanya
# Whisper) dan "render" (potongan HQ + koordinat crop dari server, pod hanya
# trim/crop/subtitle/NVENC). Job "proses" (pod tarik video penuh + preview)
# RESMI MATI. Encode (NVENC) hanya dibutuhkan job render.
ENCODE_KINDS = ("render",)
STOCK_BUDGET_SECONDS = int(_env("RG_STOCK_BUDGET_SECONDS", "600"))  # maks 10 menit


def candidates_for(kind):
    """Daftar kandidat GPU berurutan untuk satu jenis job: job encode
    (render) memakai daftar TANPA 3090; jenis lain daftar lengkap."""
    if kind in ENCODE_KINDS:
        return GPU_CANDIDATES_ENCODE
    return GPU_CANDIDATES_ASR


# Probe NVENC: pod yang gagal probe WAJIB sudah diterminasi dalam batas ini
# sejak probe dimulai (keputusan mas 2026-12-06 10:15). Timeout probe SSH
# 45 dtk (pod.py) menyisakan ruang untuk panggilan terminate API < 60 dtk.
PROBE_TERMINATE_BUDGET_SECONDS = int(_env("RG_PROBE_TERMINATE_BUDGET_SECONDS", "60"))

# Pagu biaya RESMI (mas, 2026-12-06): $0,30/job dan $0,50/hari. Penegakan
# memakai akuntansi UMUR PENUH pod (create -> terminate terkonfirmasi) +
# selisih saldo API - BUKAN jendela eksekusi pod_seconds (hasil trace biaya
# 2026-12-06 10:20: angka lama mengecilkan biaya nyata). Env produksi
# dispatcher.env diselaraskan ke nilai yang sama.
MAX_JOB_USD = float(_env("RG_MAX_JOB_USD", "0.30"))
MAX_DAY_USD = float(_env("RG_MAX_DAY_USD", "0.50"))

# Penegakan header x-app (keputusan mas 2026-12-06 10:32): default "ytclip"
# di endpoint sinkron DIHAPUS - pemanggil tanpa x-app dicatat "unknown".
# Penolakan 400 hanya dinyalakan (RG_REQUIRE_X_APP=1) SETELAH semua
# pemanggil produksi terverifikasi mengirim x-app-nya sendiri; menengakkan
# lebih awal akan mematahkan ASR produksi ytclip yang sedang aktif.
REQUIRE_X_APP = _env("RG_REQUIRE_X_APP", "0") == "1"

# Validasi media SEBELUM pod dibuat (mas 2026-12-06 11:01): ffprobe jalan
# di server/kontainer dispatcher pada semua jalur masuk media. Timeout
# keras; ffprobe gagal/hang = penolakan 400, bukan kelolosan.
FFPROBE_BIN = _env("RG_FFPROBE_BIN", "ffprobe")
FFPROBE_TIMEOUT_S = float(_env("RG_FFPROBE_TIMEOUT", "10"))

# BATAS UMUR POD per job: 15 menit (keputusan mas 2026-12-06). Dua lapis:
# (a) dispatcher membatasi budget job ke nilai ini dan men-terminate paksa pod
#     yang melewatinya; (b) watchdog DI DALAM pod men-DELETE pod-nya sendiri
#     lewat API RunPod saat batas tercapai (pod yatim pun mati walau
#     dispatcher crash). Nilai yang sama diteruskan ke pod sebagai env
#     RG_POD_MAX_SECONDS saat pod dibuat.
POD_MAX_SECONDS = int(_env("RG_POD_MAX_SECONDS", "900"))

# PRE-WARM (mas, 2026-12-06 11:52): ytclip memanggil POST /prewarm saat user
# membuka halaman pilih momen -> 1 pod boot lebih dulu dan MENUNGGU job.
# Bila tidak ada job yang memakai pod itu dalam jendela ini, pod diterminasi
# otomatis dan biayanya tetap tercatat sebagai baris ledger "prewarm" di
# queue.db (mengurangi cap harian — tidak ada pod berbayar yang tak tercatat).
# Maks 1 pod pre-warm: panggilan berikutnya saat pod hangat = no-op.
PREWARM_IDLE_SECONDS = int(_env("RG_PREWARM_IDLE_SECONDS", "180"))
# Cooldown sesudah pre-warm TERBUANG (pod mati tanpa job, tambahan mas
# 2026-12-06 12:01): pre-warm berikutnya baru boleh boot setelah jeda ini;
# panggilan selama cooldown ditolak dengan sisa detik, tanpa boot.
PREWARM_COOLDOWN_SECONDS = int(_env("RG_PREWARM_COOLDOWN_SECONDS", "600"))
# Cap pre-warm per hari WIB (tambahan mas 2026-12-06 12:01): panggilan
# ke-(cap+1) ditolak dengan alasan, tanpa boot. Penghitung terpakai vs
# terbuang per hari tersimpan persisten di queue.db (tabel prewarm_stats).
PREWARM_DAILY_MAX = int(_env("RG_PREWARM_DAILY_MAX", "10"))

# Mode penyajian unduhan /f/{token}:
# - "python" (bawaan): FileResponse uvicorn men-streaming dari path asli.
# - "xaccel": dispatcher hanya memeriksa token lalu membalas header
#   X-Accel-Redirect; NGINX yang mengirim file dari disk (sendfile) — jauh
#   lebih cepat (investigasi 2026-12-06: jalur Python hanya ±2,76 MB/s).
#   Mode ini butuh blok `location /__rg_internal/` di nginx (diff terpisah,
#   menunggu persetujuan mas) — jangan aktifkan sebelum diff itu di-apply.
DOWNLOAD_MODE = _env("RG_DOWNLOAD_MODE", "python")
XACCEL_PREFIX = _env("RG_XACCEL_PREFIX", "/__rg_internal")
# Peta awalan path container -> path host (untuk X-Accel-Redirect: nginx di
# host harus menunjuk file di path HOST-nya). Format env: "cont=host,cont=host".
_default_host_map = ("/ytclip-data=/opt/ytclip-v2/data,"
                     "/app/data=/home/imeijistudio/render-gpu/data,"
                     "/results=/home/imeijistudio/render-gpu/results")
HOST_PATH_MAP = []
for _pair in _env("RG_HOST_PATH_MAP", _default_host_map).split(","):
    if "=" in _pair:
        _c, _h = _pair.split("=", 1)
        HOST_PATH_MAP.append((_c.strip(), _h.strip()))

AIKEYS_BIN = str(HOME / ".local" / "bin" / "aikeys")
AIKEYS_RUNPOD_NAME = _env("RG_AIKEYS_RUNPOD_NAME", "runio_api_key")
SSH_KEY = Path(_env("RG_SSH_KEY", str(HOME / ".ssh" / "runpod_ed25519")))
SSH_PUB = Path(str(SSH_KEY) + ".pub")

TOKEN_TTL_SECONDS = int(_env("RG_TOKEN_TTL_SECONDS", "3600"))  # tautan file: 1 jam
# Endpoint transkripsi SINKRON (kontrak quas/ytclip): koneksi ditahan sampai job selesai.
# Worker ytclip timeout 1200 dtk/potongan -> batas tunggu kita 1150 dtk agar tidak memotong.
TRANSCRIBE_WAIT_TIMEOUT = int(_env("RG_TRANSCRIBE_WAIT_TIMEOUT", "1150"))
# Dedupe POST transkripsi berulang (worker bisa retry 3x tanpa idempotency key):
# hash file+parameter yang sama dalam jendela ini menempel ke job/hasil yang sama.
DEDUPE_TTL_SECONDS = int(_env("RG_DEDUPE_TTL_SECONDS", "3600"))
# Token API opsional untuk endpoint transkripsi (keputusan: TIDAK wajib — lihat MD).
ASR_KEY = _env("RG_ASR_KEY", "")

for _d in (DATA_DIR, JOBS_DIR, RESULTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
COST_LOG.parent.mkdir(parents=True, exist_ok=True)
