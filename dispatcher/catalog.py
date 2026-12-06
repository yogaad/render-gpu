"""Katalog GPU RunPod (GraphQL `gpuTypes`) — sumber daftar kandidat per job.

Kebijakan mas 2026-12-06 12:51: KHUSUS Community Cloud. DITAMBAH mas
2026-12-06 15:07: Secure Cloud boleh dipakai sebagai FALLBACK TERAKHIR
bila seluruh kandidat Community gagal — jenis GPU sama/setara, harga
Secure <= config.SECURE_MAX_PRICE_USD ($0,50/jam), di balik saklar
config.SECURE_FALLBACK_ENABLED (bawaan mati). Modul ini hanya MENYEDIAKAN
daftarnya; keputusan memakainya ada di service._start_session:

- ASR: GPU Community APA PUN dengan VRAM >= config.MIN_ASR_VRAM_GB (16 GB),
  harga Community <= config.MAX_GPU_PRICE_USD ($0,30/jam), TANPA syarat
  NVENC. Diurutkan dari harga katalog aktual termurah.
- Render: hanya model NVENC TERVERIFIKASI (config.GPU_CANDIDATES_ENCODE),
  harga dari katalog, aturan batas yang sama, termurah dulu. Probe NVENC
  tetap wajib di pod (service._start_session) — katalog tidak menggantikannya.

Harga satu tipe tidak terbaca (null/0) -> tipe DISINGKIRKAN (konservatif:
jangan diam-diam memakai GPU yang mungkin di atas batas). Katalog gagal
dibaca sama sekali -> cadangan statis config.STATIC_GPU_CATALOG (snapshot
katalog teramati 2026-12-06) dengan aturan yang sama persis. Backend mock
(tes): katalog dianggap tidak tersedia -> selalu cadangan statis, TANPA
jaringan, agar tes deterministik.
"""
import time

import httpx

from . import config

GQL = "https://api.runpod.io/graphql"
_QUERY = "query { gpuTypes { id memoryInGb communityPrice securePrice } }"

_cache = {"at": 0.0, "types": None}


def fetch_types(force=False):
    """Daftar tipe GPU katalog: [{id, vram_gb, community_price}] atau None
    bila katalog tidak tersedia (mock / jaringan gagal tanpa cache)."""
    now = time.time()
    if (not force and _cache["types"] is not None
            and now - _cache["at"] < config.CATALOG_TTL_SECONDS):
        return _cache["types"]
    if config.RUNPOD_BACKEND == "mock":
        return None
    try:
        from .runpod import _api_key
        key = _api_key()
        with httpx.Client(timeout=30) as c:
            r = c.post(GQL, json={"query": _QUERY},
                       headers={"Authorization": f"Bearer {key}",
                                "Content-Type": "application/json"})
        rows = r.json()["data"]["gpuTypes"]
        types = [{"id": g["id"], "vram_gb": g.get("memoryInGb"),
                  "community_price": g.get("communityPrice"),
                  "secure_price": g.get("securePrice")} for g in rows]
    except Exception:
        return _cache["types"]  # cache lama (bisa None) — pemanggil jatuh ke statis
    _cache.update(at=now, types=types)
    return types


def _pool(cloud="COMMUNITY"):
    """Kolam kandidat mentah [(gpu_id, harga, vram_gb)] untuk satu cloud
    yang LOLOS batas harganya: harga terbaca, > 0, dan <= batas cloud itu
    (Community: MAX_GPU_PRICE_USD; Secure: SECURE_MAX_PRICE_USD). Dari
    katalog runtime bila ada; selain itu dari snapshot statis — yang HANYA
    memuat harga Community, jadi kolam Secure dari snapshot = KOSONG
    (konservatif: jangan mengarang harga Secure)."""
    if cloud == "SECURE":
        key, cap = "secure_price", config.SECURE_MAX_PRICE_USD
    else:
        key, cap = "community_price", config.MAX_GPU_PRICE_USD
    types = fetch_types()
    if types is None:
        if cloud == "SECURE":
            return []
        return [(gid, rate, vram) for gid, vram, rate
                in config.STATIC_GPU_CATALOG
                if 0 < rate <= cap]
    out = []
    for t in types:
        p = t.get(key)
        if p is None or p <= 0 or p > cap:
            continue  # harga tak terbaca / di atas batas -> konservatif: singkirkan
        out.append((t["id"], float(p), t.get("vram_gb")))
    return out


def asr_candidates(cloud="COMMUNITY"):
    """Kandidat job ASR: cloud terpilih, VRAM >= MIN_ASR_VRAM_GB, <= batas
    harga cloud itu, termurah dulu (seri: nama). TANPA syarat NVENC."""
    pool = [x for x in _pool(cloud) if (x[2] or 0) >= config.MIN_ASR_VRAM_GB]
    pool.sort(key=lambda x: (x[1], x[0]))
    return [(gid, rate) for gid, rate, _ in pool]


def render_candidates(cloud="COMMUNITY"):
    """Kandidat job render: HANYA model NVENC terverifikasi, harga katalog
    cloud terpilih, <= batas harga cloud itu, termurah dulu. Model
    terverifikasi yang tidak terbaca harganya di katalog yang BERHASIL
    dibaca ikut tersingkir (konservatif)."""
    verified = {gid for gid, _ in config.GPU_CANDIDATES_ENCODE}
    pool = [x for x in _pool(cloud) if x[0] in verified]
    pool.sort(key=lambda x: (x[1], x[0]))
    return [(gid, rate) for gid, rate, _ in pool]
