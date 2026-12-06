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


# Info versi ASLI dari CI: deploy.yml menyuntik env ini dari
# `git log origin/master -1` saat deploy (perintah mas 2026-12-06 14:07).
# Di luar CI env kosong -> None -> /health menampilkan null (jujur,
# tidak ada nilai tulis-tangan di kode).
APP_VERSION = _env("APP_VERSION", None)
APP_COMMIT_URL = _env("APP_COMMIT_URL", None)
APP_COMMIT_MESSAGE = _env("APP_COMMIT_MESSAGE", None)
APP_DEPLOYED_AT = _env("APP_DEPLOYED_AT", None)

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

# Kebijakan stok GPU (mas, 2026-12-06 12:51 — MENGGANTIKAN daftar tetap
# 03:06/10:15): KHUSUS Community Cloud, Secure Cloud TIDAK dipakai.
# Daftar kandidat kini DIBANGUN DARI KATALOG RunPod saat runtime
# (dispatcher/catalog.py, GraphQL gpuTypes — harga Community aktual),
# diurutkan dari yang termurah:
# - ASR: GPU Community APA PUN dengan VRAM >= MIN_ASR_VRAM_GB, harga
#   <= MAX_GPU_PRICE_USD, TANPA syarat/probe NVENC (Whisper tidak butuh
#   encode). RTX 3090 sah untuk ASR.
# - Render: HANYA model NVENC TERVERIFIKASI di GPU_CANDIDATES_ENCODE
#   (3090 tetap DILARANG untuk render — NVENC gagal di 3 host Community
#   semalam, keputusan mas 2026-12-06 10:15) + probe NVENC tetap wajib.
#   RTX 4080 & 4080 SUPER DITAMBAHKAN mas 2026-12-06 13:33 (probe NVENC
#   tetap wajib; host gagal probe DITANDAI persisten di kv bad_hosts dan
#   tidak dicoba lagi — service._mark_bad_host).
# Harga satu tipe tidak terbaca -> tipe disingkirkan (konservatif).
# Katalog gagal dibaca -> STATIC_GPU_CATALOG di bawah (snapshot katalog
# teramati 2026-12-06) dengan aturan yang sama. Tarif pod aktual dari
# respons API (costPerHr) tetap menimpa tarif daftar bila tersedia.
MAX_GPU_PRICE_USD = float(_env("RG_MAX_GPU_PRICE_USD", "0.30"))
MIN_ASR_VRAM_GB = int(_env("RG_MIN_ASR_VRAM_GB", "16"))
CATALOG_TTL_SECONDS = int(_env("RG_CATALOG_TTL_SECONDS", "600"))
# Model NVENC terverifikasi untuk render (nama + tarif statis cadangan).
GPU_CANDIDATES_ENCODE = [
    ("NVIDIA RTX A5000", 0.16),
    ("NVIDIA RTX A4000", 0.17),
    ("NVIDIA RTX A4500", 0.19),
    ("NVIDIA RTX 4000 Ada Generation", 0.20),
    ("NVIDIA GeForce RTX 4080", 0.27),
    ("NVIDIA GeForce RTX 4080 SUPER", 0.28),
]
# Snapshot katalog Community (id, VRAM GB, $/jam) teramati 2026-12-06 —
# HANYA cadangan saat katalog runtime tidak terbaca; aturan harga/VRAM
# yang sama diterapkan di atasnya (dispatcher/catalog.py).
STATIC_GPU_CATALOG = [
    ("NVIDIA RTX A5000", 24, 0.16),
    ("NVIDIA RTX A4000", 16, 0.17),
    ("NVIDIA RTX A4500", 20, 0.19),
    ("NVIDIA RTX 4000 Ada Generation", 20, 0.20),
    ("NVIDIA GeForce RTX 3090", 24, 0.22),
    ("Tesla V100-SXM2-16GB", 16, 0.23),
    ("NVIDIA GeForce RTX 3090 Ti", 24, 0.27),
    ("NVIDIA GeForce RTX 4080", 16, 0.27),
    ("NVIDIA GeForce RTX 4080 SUPER", 16, 0.28),
]
# Nama lama dipertahankan demi kompatibilitas (daftar statis ASR, termurah
# dulu). Daftar HIDUP ada di dispatcher.catalog (dipakai candidates_for).
GPU_CANDIDATES = [(gid, rate) for gid, _vram, rate in
                  sorted(STATIC_GPU_CATALOG, key=lambda x: (x[2], x[0]))
                  if rate <= MAX_GPU_PRICE_USD]
GPU_CANDIDATES_ASR = GPU_CANDIDATES
GPU_PRIMARY = GPU_CANDIDATES_ENCODE[0][0]
GPU_PRIMARY_RATE = GPU_CANDIDATES_ENCODE[0][1]
# Model job resmi (mas, 2026-12-06): hanya "asr" (bahan AUDIO saja, pod hanya
# Whisper) dan "render" (potongan HQ + koordinat crop dari server, pod hanya
# trim/crop/subtitle/NVENC). Job "proses" (pod tarik video penuh + preview)
# RESMI MATI. Encode (NVENC) hanya dibutuhkan job render.
ENCODE_KINDS = ("render",)
# Batas tunggu stok per job (mas, 2026-12-06 12:51): sapu kandidat dibatasi
# total detik ini sejak upaya create pertama; lewat -> job jatuh ke fallback
# dengan alasan "fallback: stok" (render -> klien lanjut CPU; asr -> Groq).
# Upaya yang sedang berjalan (pod terlanjur dibuat, menunggu SSH/probe)
# dibiarkan selesai — yang dilarang adalah MEMULAI upaya baru sesudah batas.
STOCK_BUDGET_SECONDS = int(_env("RG_STOCK_BUDGET_SECONDS", "90"))
# Pengecualian PRE-WARM (mas, 2026-12-06 12:55): tidak ada user yang
# menunggu, jadi pod pre-warm boleh berburu stok lebih lama — maks 5 menit.
# Lewat itu pre-warm BATAL: tidak dihitung ke cap boot harian, tidak kena
# cooldown (pod tidak pernah ada), ledger mencatat "stok-batal" biaya $0.
PREWARM_STOCK_BUDGET_SECONDS = int(_env("RG_PREWARM_STOCK_BUDGET_SECONDS", "300"))
# BATAS KERAS RENDER (mas, 2026-12-06 13:33): job render wajib mendapat pod
# SIAP dalam total detik ini SEJAK JOB MASUK (created_at) — BUKAN sejak
# perburuan dimulai. Lewat batas saat pod masih boot -> pod DI-TERMINATE,
# job jatuh ke "fallback: stok", dan biaya umur pod s/d terminate TETAP
# dicatat ke job itu (cost_usd + stock_wait_s = waktu aktual s/d batas).
# Berbeda dari budget stok biasa yang hanya melarang create baru. Hanya
# berlaku job render; pre-warm tetap aturan 300 dtk.
RENDER_STOCK_HARD_SECONDS = int(_env("RG_RENDER_STOCK_HARD_SECONDS", "120"))

# BATAS KERAS ASR (mas 2026-12-06 14:30): total waktu menyalakan sesi untuk
# job ASR dibatasi KERAS sejak job masuk (created_at + nilai ini), pola yang
# sama dengan render. Latar: 2026-12-06 14:18 & 14:23 dua job ASR produksi
# menunggu 251-255 dtk karena pod A4500 yang didapat tidak pernah siap SSH
# dan wait_ssh 240 dtk tidak dipotong budget stok biasa -> klien menerima
# 502 setelah +-4,5 menit. Dengan batas ini pod yang diam/error dibunuh
# terkonfirmasi paling lambat pada batasnya, job langsung "fallback: stok"
# (klien pindah ke Groq/lokal), dan biaya umur pod gagal-boot TETAP tercatat
# ke ledger job. Bawaan 55 = perintah mas 2026-12-06 14:55 (diturunkan
# dari 60): batas keras 60 terbukti menghasilkan 63-66 dtk terlihat-klien
# (waktu konfirmasi terminate + polling), jadi 55 memberi ruang agar angka
# yang dilihat klien pun < 60 dtk.
ASR_STOCK_HARD_SECONDS = int(_env("RG_ASR_STOCK_HARD_SECONDS", "55"))

# FALLBACK SECURE CLOUD (mas 2026-12-06 15:07 — pengecualian resmi atas
# kebijakan Community-saja 12:51, HANYA sebagai jalan terakhir): bila SEMUA
# kandidat Community gagal didapat, dispatcher boleh mencoba Secure Cloud
# dengan jenis GPU yang sama/setara (ASR: VRAM >= MIN_ASR_VRAM_GB; render:
# hanya model NVENC terverifikasi), harga Secure <= SECURE_MAX_PRICE_USD
# ($0,50/jam). Cap biaya TIDAK berubah: $0,30/job & $0,50/hari dari umur
# penuh pod. Saklar bawaan 0 (aturan tim); produksi menyalakan lewat env
# RG_SECURE_FALLBACK_ENABLED=1 sesudah wex LULUS + merge Exort.
SECURE_FALLBACK_ENABLED = _env("RG_SECURE_FALLBACK_ENABLED", "0") == "1"
SECURE_MAX_PRICE_USD = float(_env("RG_SECURE_MAX_PRICE_USD", "0.50"))
# Batas tunggu SSH per upaya Community BILA fallback Secure aktif:
# pod Community yang menggantung (tercipta tapi tak pernah siap/hilang)
# tidak boleh menghabiskan jendela buruan — sapuan harus sempat mencapai
# kandidat Secure sebelum batas keras job (bukti lapangan 15:13: pod
# A4500 hilang, wait_ssh membakar 150 dtk, Secure tak pernah dicoba).
SECURE_COMMUNITY_SSH_CAP_SECONDS = int(_env("RG_SECURE_COMMUNITY_SSH_CAP_SECONDS", "45"))
# Batas yang sama untuk upaya SECURE: pod Secure yang menggantung (bukti
# lapangan 16:12: RTX 2000 Ada hidup 152 dtk tanpa pernah siap SSH, biaya
# bash,0102) tidak boleh menghabiskan seluruh jendela — buruan harus sempat
# mencoba kandidat Secure berikutnya sebelum batas keras.
SECURE_SSH_CAP_SECONDS = int(_env("RG_SECURE_SSH_CAP_SECONDS", "60"))


def candidates_for(kind, cloud="COMMUNITY"):
    """Daftar kandidat GPU berurutan (termurah dulu) untuk satu jenis job,
    dibangun dari katalog RunPod runtime (dispatcher/catalog.py): render ->
    hanya model NVENC terverifikasi; jenis lain -> semua GPU cloud itu
    dengan VRAM >= MIN_ASR_VRAM_GB dalam batas harganya (Community
    <= MAX_GPU_PRICE_USD; Secure <= SECURE_MAX_PRICE_USD), tanpa syarat
    NVENC. cloud="SECURE" hanya dipakai sebagai fallback terakhir
    (SECURE_FALLBACK_ENABLED) sesudah sapuan Community gagal total."""
    from . import catalog
    if kind in ENCODE_KINDS:
        return catalog.render_candidates(cloud=cloud)
    return catalog.asr_candidates(cloud=cloud)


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

# BATCH (Rubick, Exort 2026-12-06 22:52): sesudah job terakhir sebuah
# batch selesai, pod ditahan selama jendela ini menunggu job berikutnya
# dari batch yang sama (jeda antar-gelombang >4 klip) sebelum terminate.
SESSION_IDLE_GRACE_SECONDS = int(_env("RG_SESSION_IDLE_GRACE_SECONDS", "25"))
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
