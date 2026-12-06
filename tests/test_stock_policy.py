"""Tes kebijakan stok GPU mas 2026-12-06 12:51 + pengecualian pre-warm 12:55.

- Daftar kandidat DARI KATALOG: ASR = Community apa pun VRAM >= 16 GB,
  harga <= $0,30/jam, termurah dulu, tanpa syarat NVENC; render = hanya
  model NVENC terverifikasi dalam batas harga yang sama.
- Batas tunggu stok 90 dtk per job -> fallback beralasan persis
  "fallback: stok" + stock_wait_s tercatat di ledger.
- Pre-warm: budget stok terpisah 300 dtk; batal-stok -> ledger jelas,
  cap boot harian TIDAK berkurang, TANPA cooldown.
Semua tanpa pod sungguhan (client palsu / katalog palsu), tanpa biaya.
"""
import json

from dispatcher import catalog, config, db, service


# ---------------- daftar kandidat dari katalog ----------------

FAKE_TYPES = [
    {"id": "NVIDIA RTX A5000", "vram_gb": 24, "community_price": 0.19},
    {"id": "NVIDIA RTX A4000", "vram_gb": 16, "community_price": 0.15},
    # di atas batas harga -> tersingkir juga dari render walau terverifikasi
    {"id": "NVIDIA RTX A4500", "vram_gb": 20, "community_price": 0.35},
    {"id": "NVIDIA RTX 4000 Ada Generation", "vram_gb": 20, "community_price": 0.20},
    {"id": "NVIDIA GeForce RTX 4090", "vram_gb": 24, "community_price": 0.34},  # > $0,30
    {"id": "NVIDIA GeForce RTX 4080", "vram_gb": 16, "community_price": 0.27},  # ASR + render (terverifikasi 13:33)
    {"id": "NVIDIA GeForce RTX 3080", "vram_gb": 10, "community_price": 0.17},  # VRAM < 16
    {"id": "NVIDIA L4", "vram_gb": 24, "community_price": None},                # harga tak terbaca
    {"id": "NVIDIA A40", "vram_gb": 48, "community_price": 0.0},                # harga 0
]


def test_asr_candidates_from_catalog(monkeypatch):
    monkeypatch.setattr(catalog, "fetch_types", lambda force=False: FAKE_TYPES)
    got = catalog.asr_candidates()
    ids = [g for g, _ in got]
    assert "NVIDIA GeForce RTX 4080" in ids      # >=16 GB non-NVENC: sah untuk ASR
    assert "NVIDIA GeForce RTX 4090" not in ids  # harga di atas $0,30
    assert "NVIDIA GeForce RTX 3080" not in ids  # VRAM < 16 GB
    assert "NVIDIA L4" not in ids                # harga tidak terbaca -> konservatif
    assert "NVIDIA A40" not in ids               # harga 0 -> konservatif
    rates = [r for _, r in got]
    assert rates == sorted(rates)                # termurah dulu
    assert got[0] == ("NVIDIA RTX A4000", 0.15)  # termurah di katalog palsu


def test_render_candidates_verified_only(monkeypatch):
    monkeypatch.setattr(catalog, "fetch_types", lambda force=False: FAKE_TYPES)
    got = catalog.render_candidates()
    ids = [g for g, _ in got]
    assert set(ids) == {"NVIDIA RTX A5000", "NVIDIA RTX A4000",
                        "NVIDIA RTX 4000 Ada Generation",
                        "NVIDIA GeForce RTX 4080"}
    assert "NVIDIA RTX A4500" not in ids         # terverifikasi tapi $0,35 > batas
    assert "NVIDIA GeForce RTX 4090" not in ids  # bukan model terverifikasi
    assert "NVIDIA GeForce RTX 3090" not in ids  # tetap dilarang untuk render
    rates = [r for _, r in got]
    assert rates == sorted(rates)


def test_catalog_down_falls_back_to_static(monkeypatch):
    monkeypatch.setattr(catalog, "fetch_types", lambda force=False: None)
    asr = catalog.asr_candidates()
    assert asr and all(r <= config.MAX_GPU_PRICE_USD for _, r in asr)
    assert "NVIDIA GeForce RTX 3090" in [g for g, _ in asr]
    enc = catalog.render_candidates()
    assert [g for g, _ in enc] == [g for g, _ in config.GPU_CANDIDATES_ENCODE]


# ---------------- batas tunggu stok 90 dtk -> "fallback: stok" ----------------

class _NoStockClient:
    """Client RunPod palsu: stok kosong total (create tidak menghasilkan pod)."""

    def __init__(self):
        self.attempted = []

    def create_pod(self, name, gpu):
        self.attempted.append(gpu)
        return None

    def get_pod(self, pod_id):
        return {}

    def terminate(self, pod_id):
        pass

    def balance(self):
        return 9.99


def _patch_no_stock(monkeypatch, budget=1):
    client = _NoStockClient()
    monkeypatch.setattr(config, "EXECUTOR", "ssh")
    monkeypatch.setattr(service, "_client", client)
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(config, "STOCK_BUDGET_SECONDS", budget)
    monkeypatch.setattr(service.time, "sleep", lambda *_: None)
    return client


def _assert_stock_fallback(jid):
    job = db.get_job(jid)
    assert job["status"] == "fallback"
    assert job["error"].startswith("fallback: stok"), job["error"]
    assert job["stock_wait_s"] >= 1.0, job["stock_wait_s"]
    lines = [json.loads(l) for l in open(config.COST_LOG) if l.strip()]
    entry = [l for l in lines if l["job_id"] == jid][-1]
    assert entry["note"] == "fallback: stok"
    assert entry["stock_wait_s"] >= 1.0


def test_asr_stock_exhausted_falls_back_with_reason(monkeypatch, tmp_path):
    _patch_no_stock(monkeypatch)
    material = tmp_path / "a.flac"
    material.write_bytes(b"fLaC-stok")
    jid = db.new_job("ytclip", "asr", {"language": "id"}, str(material))
    service._process(db.get_job(jid))
    _assert_stock_fallback(jid)


def test_render_stock_exhausted_falls_back_with_reason(monkeypatch, tmp_path):
    client = _patch_no_stock(monkeypatch)
    material = tmp_path / "v.mp4"
    material.write_bytes(b"video-stok")
    jid = db.new_job("ytclip", "render", {}, str(material))
    service._process(db.get_job(jid))
    _assert_stock_fallback(jid)
    # render hanya berburu di daftar NVENC terverifikasi — 3090 tak pernah dicoba
    assert "NVIDIA GeForce RTX 3090" not in client.attempted
    assert set(client.attempted) == {g for g, _ in config.GPU_CANDIDATES_ENCODE}


def test_stock_wait_recorded_on_success(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "_session", None)
    material = tmp_path / "ok.flac"
    material.write_bytes(b"fLaC-ok")
    jid = db.new_job("ytclip", "asr", {"language": "id"}, str(material))
    service._process(db.get_job(jid))
    job = db.get_job(jid)
    assert job["status"] == "done"
    assert job["stock_wait_s"] == 0  # mock: pod tanpa berburu stok


# ---------------- pre-warm: budget 300 + batal-stok tanpa cap/cooldown ----------------

def test_prewarm_stock_cancel_no_cap_no_cooldown(monkeypatch):
    _patch_no_stock(monkeypatch)
    monkeypatch.setattr(config, "PREWARM_STOCK_BUDGET_SECONDS", 1)
    monkeypatch.setattr(config, "PREWARM_DAILY_MAX", 1000)  # isolasi dari tes lain
    monkeypatch.setattr(service, "_prewarm_req", None)
    stats0 = db.prewarm_stats()
    res = service.request_prewarm("ytclip")
    assert res["status"] == "warming"
    lid = service._prewarm_req["ledger_id"]
    service._start_prewarm_session()
    row = db.get_job(lid)
    assert row["status"] == "failed"
    assert "stok-batal" in row["error"], row["error"]
    assert row["cost_usd"] == 0                # pod tidak pernah ada -> $0
    assert row["stock_wait_s"] >= 1.0          # tunggu stok tetap tercatat
    stats1 = db.prewarm_stats()
    assert stats1["booted"] == stats0["booted"]    # cap boot TIDAK berkurang
    assert stats1["wasted"] == stats0["wasted"]    # bukan pre-warm terbuang
    assert service._cooldown_remaining_s() == 0    # TANPA cooldown
    res2 = service.request_prewarm("ytclip")       # boleh langsung coba lagi
    assert res2["status"] == "warming"


def test_prewarm_uses_own_stock_budget(monkeypatch):
    """_start_prewarm_session meneruskan PREWARM_STOCK_BUDGET_SECONDS (300),
    bukan budget job 90 — dibuktikan dari argumen yang diterima _start_session."""
    seen = {}

    def fake_start(job, dedicated=False, stock_budget_s=None):
        seen["budget"] = stock_budget_s
        err = service.PodError("GPU_STOCK_EXHAUSTED: kosong")
        err.stock_wait_s = 300.0
        raise err

    monkeypatch.setattr(service, "_start_session", fake_start)
    monkeypatch.setattr(service, "_prewarm_req", None)
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(config, "PREWARM_DAILY_MAX", 1000)
    res = service.request_prewarm("ytclip")
    assert res["status"] == "warming"
    lid = service._prewarm_req["ledger_id"]
    service._start_prewarm_session()
    assert seen["budget"] == config.PREWARM_STOCK_BUDGET_SECONDS == 300
    row = db.get_job(lid)
    assert "stok-batal" in row["error"] and row["stock_wait_s"] == 300.0
