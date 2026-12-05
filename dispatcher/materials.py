"""Penanganan file bahan job — TANPA PENYALINAN (keputusan mas, 2026-12-06).

Pelanggaran yang diperbaiki: saat tes biaya, source 959 MB DISALIN ke folder
job dispatcher (data/jobs/tes-biaya/source.mp4). Itu melanggar aturan
"jangan salin video" — disk server sempit dan salinan byte murni pemborosan.

Desain (satu-satunya mekanisme yang diandalkan):

- File bahan SELALU disajikan LANGSUNG dari path aslinya. Token unduhan
  /f/{token} men-streaming byte dari lokasi file itu berada (FileResponse
  atas path asli); mode scp pun membaca dari path asli yang sama.
- Sumber di volume ytclip (/ytclip-data, mount read-only): job hanya
  mencatat referensi path + token. Dispatcher TIDAK PERNAH menyalin,
  memindahkan, atau menghapus file asli di volume itu.
- Hardlink ke folder job hanya OPTIMASI OPSIONAL bila kebetulan satu
  filesystem (try_hardlink). Antar mount di container hardlink biasanya
  GAGAL (EXDEV) — kegagalan berarti lanjut streaming langsung dari path
  asli, tercatat di log. TIDAK ADA fallback copy di jalur mana pun; modul
  ini sengaja tidak memiliki fungsi penyalinan sama sekali.
- File yang memang lahir di folder job dispatcher (unduhan params.source_url
  di service._prepare_material, unggahan potongan ASR di main._transcribe)
  bukan salinan — itu file aslinya, dan hanya file seperti itulah yang boleh
  dihapus dispatcher saat pembersihan job.
"""
import logging
import os
from pathlib import Path

from . import config

log = logging.getLogger("dispatcher.materials")


def to_container_path(path):
    """Petakan path host volume ytclip -> path container; path lain apa adanya."""
    p = Path(path)
    host = Path(config.YTCLIP_HOST_PREFIX)
    try:
        rel = p.relative_to(host)
    except ValueError:
        return p
    return Path(config.YTCLIP_DATA_DIR) / rel


def is_ytclip_source(path):
    """True bila path (setelah pemetaan host->container) berada di volume ytclip."""
    p = to_container_path(path)
    root = Path(config.YTCLIP_DATA_DIR)
    return p == root or root in p.parents


def classify(path):
    """'ytclip' (volume read-only) | 'jobs' (milik dispatcher) | 'local' (path lokal lain)."""
    p = to_container_path(path)
    if is_ytclip_source(p):
        return "ytclip"
    if Path(config.JOBS_DIR) in p.parents:
        return "jobs"
    return "local"


def serve_path(material_path):
    """Path yang didaftarkan ke token unduhan / dibaca transfer: SELALU path
    asli file (setelah pemetaan host->container). Tidak pernah salinan."""
    return to_container_path(material_path)


def download_url(job):
    """Buat token unduhan untuk bahan job dan kembalikan URL tarik pod.

    Token menunjuk LANGSUNG ke path asli bahan (serve_path) — pod menarik
    byte dari lokasi asli file, dispatcher hanya men-streaming-nya.
    """
    from . import db  # impor lokal: hindari siklus modul

    p = serve_path(job["material_path"])
    token = db.create_token(job["id"], str(p), "download")
    return f"{config.PUBLIC_BASE}/{token}"


def try_hardlink(src, dest_dir):
    """Optimasi OPSIONAL: coba hardlink src ke dest_dir/src.name.

    Berhasil -> (path_link, "hardlink"). Gagal (EXDEV antar mount, izin,
    sudah ada, dll) -> (src, "direct") dan tercatat di log: pemanggil lanjut
    streaming langsung dari path asli. Kegagalan BUKAN alasan menyalin —
    fungsi ini tidak pernah menyalin byte.
    """
    src = Path(src)
    dest_dir = Path(dest_dir)
    dest = dest_dir / src.name
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            if os.path.samefile(dest, src):
                return dest, "hardlink"
            raise FileExistsError(f"{dest} sudah ada dan bukan file yang sama")
        os.link(src, dest)
        log.info("hardlink bahan %s -> %s (optimasi satu filesystem)", src, dest)
        return dest, "hardlink"
    except OSError as e:
        log.warning("hardlink %s -> %s gagal (%s); lanjut streaming langsung "
                    "dari path asli — tanpa penyalinan", src, dest, e)
        return src, "direct"


def to_host_path(path):
    """Petakan path container -> path host (untuk X-Accel-Redirect: nginx
    berjalan di host dan mengirim file dari path HOST-nya — tetap path asli
    file yang sama, tanpa penyalinan). None bila path tidak terpetakan
    (pemanggil jatuh kembali ke streaming Python)."""
    p = to_container_path(path)
    for c_prefix, h_prefix in config.HOST_PATH_MAP:
        c = Path(c_prefix)
        if p == c or c in p.parents:
            return str(Path(h_prefix) / p.relative_to(c))
    return None


def dispatcher_may_delete(path):
    """True HANYA untuk file milik dispatcher sendiri di JOBS_DIR (unduhan
    source_url / unggahan ASR / file spec). File di volume ytclip TIDAK
    PERNAH boleh dihapus dispatcher; path lokal lain juga bukan miliknya."""
    p = to_container_path(path)
    if is_ytclip_source(p):
        return False
    return Path(config.JOBS_DIR) in p.parents
