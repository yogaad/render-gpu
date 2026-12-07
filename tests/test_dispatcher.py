"""Tes dispatcher dengan backend mock (tanpa pod sungguhan, tanpa biaya).

Jalankan dari root repo:  RG_RUNPOD_BACKEND=mock RG_EXECUTOR=mock .venv/bin/pytest tests/ -q
Env mock HARUS diset sebelum modul dispatcher diimpor (lihat conftest.py).
"""
import io
import json
import time

from fastapi.testclient import TestClient

from dispatcher import db
from dispatcher.main import app
from mediautil import audio_bytes


def _wait_done(client, jid, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/jobs/{jid}")
        if r.json()["status"] in ("done", "failed", "fallback"):
            return r.json()
        time.sleep(0.3)
    raise AssertionError("job tidak selesai dalam batas waktu")


def test_health():
    with TestClient(app) as c:
        r = c.get("/health")
        assert r.status_code == 200 and r.json()["ok"] is True


def test_job_asr_flow(tmp_path):
    material = tmp_path / "chunk.flac"
    material.write_bytes(audio_bytes(20))
    with TestClient(app) as c:
        r = c.post("/jobs", json={"app": "ytclip", "kind": "asr",
                                  "material_path": str(material),
                                  "params": {"language": "id"}})
        assert r.status_code == 201
        job = _wait_done(c, r.json()["id"])
        assert job["status"] == "done"
        assert job["result"]["transcript"]["words"], "words wajib ada"
        assert job["cost_usd"] == 0  # mock: tanpa biaya


def test_job_validation(tmp_path):
    with TestClient(app) as c:
        assert c.post("/jobs", json={"app": "x", "kind": "bogus"}).status_code == 400
        assert c.post("/jobs", json={"app": "x", "kind": "asr",
                                     "material_path": "/tidak/ada.flac"}).status_code == 400
        assert c.get("/jobs/tidakada").status_code == 404


def test_transcription_sync_and_dedupe():
    payload = audio_bytes(21)
    files = {"file": ("chunk.flac", io.BytesIO(payload), "audio/flac")}
    data = {"model": "whisper-large-v3-turbo", "response_format": "verbose_json",
            "timestamp_granularities[]": ["word", "segment"], "language": "id"}
    with TestClient(app) as c:
        r1 = c.post("/v1/audio/transcriptions", files=files, data=data)
        assert r1.status_code == 200
        body = r1.json()
        assert body["segments"] and body["segments"][0]["words"], "words asli wajib ada di verbose_json"
        n_jobs = len(db.active_jobs())
        # POST ulang identik (retry worker tanpa idempotency key) -> hasil cache, bukan job baru
        files2 = {"file": ("chunk.flac", io.BytesIO(payload), "audio/flac")}
        r2 = c.post("/v1/audio/transcriptions", files=files2, data=data)
        assert r2.status_code == 200 and r2.json() == body
        assert len(db.active_jobs()) == n_jobs


def test_daily_cap_marks_fallback(tmp_path, monkeypatch):
    from dispatcher import config, service
    material = tmp_path / "cap.flac"
    material.write_bytes(b"fLaC-cap")
    monkeypatch.setattr(config, "MAX_DAY_USD", 0.0)  # batas 0 -> semua job harus fallback biaya
    jid = db.new_job("ytclip", "asr", {"language": "id"}, str(material))
    service._process(db.get_job(jid))
    job = db.get_job(jid)
    assert job["status"] == "fallback" and "batas biaya harian" in job["error"]


def test_file_token_expiry(tmp_path):
    f = tmp_path / "bahan.mp4"
    f.write_bytes(b"video-mock")
    token = db.create_token("jobx", str(f), "download")
    with TestClient(app) as c:
        r = c.get(f"/f/{token}")
        assert r.status_code == 200 and r.content == b"video-mock"
        assert c.get("/f/token-ngawur").status_code == 404
    import dispatcher.db as dbmod
    with dbmod._lock:
        dbmod._db.execute("UPDATE tokens SET expires_at=0 WHERE token=?", (token,))
        dbmod._db.commit()
    with TestClient(app) as c:
        assert c.get(f"/f/{token}").status_code == 404  # kedaluwarsa -> ditolak


def test_job_proses_retired(tmp_path):
    """Model job resmi mas (2026-12-06): job 'proses' RESMI MATI -> ditolak 400.
    Yang berlaku: 'asr' (bahan audio saja) dan 'render' (potongan HQ +
    koordinat crop dari server)."""
    material = tmp_path / "source.mp4"
    material.write_bytes(b"video-mock")
    with TestClient(app) as c:
        r = c.post("/jobs", json={"app": "ytclip", "kind": "proses",
                                  "material_path": str(material),
                                  "params": {"language": "id"}})
        assert r.status_code == 400


def test_gpu_candidate_order():
    """Kebijakan stok mas 2026-12-06 12:51: daftar dibangun dari katalog
    (di tes backend mock -> cadangan statis), Community saja, harga
    <= $0,30/jam, termurah dulu. Render HANYA model NVENC terverifikasi
    (3090 dilarang, keputusan 10:15 tetap); ASR semua Community >= 16 GB
    tanpa syarat NVENC (3090 sah). Batas tunggu stok 90 dtk; pre-warm
    300 dtk (pengecualian 12:55)."""
    from dispatcher import config
    assert config.STOCK_BUDGET_SECONDS == 90
    assert config.PREWARM_STOCK_BUDGET_SECONDS == 300
    assert config.RENDER_STOCK_HARD_SECONDS == 150  # batas keras render (naik dari 120, 2026-12-07: gugus gagal stock_wait 118-129 dtk)
    assert config.MAX_GPU_PRICE_USD == 0.30
    assert config.MIN_ASR_VRAM_GB == 16
    assert config.ENCODE_KINDS == ("render",)  # 'proses' pensiun; ASR tak butuh NVENC
    enc = config.candidates_for("render")
    assert [g for g, _ in enc] == ["NVIDIA RTX A5000", "NVIDIA RTX A4000",
                                   "NVIDIA RTX A4500",
                                   "NVIDIA RTX 4000 Ada Generation",
                                   "NVIDIA GeForce RTX 4080",
                                   "NVIDIA GeForce RTX 4080 SUPER"]
    assert "NVIDIA GeForce RTX 3090" not in [g for g, _ in enc]
    asr = config.candidates_for("asr")
    rates = [r for _, r in asr]
    assert rates == sorted(rates) and all(r <= 0.30 for r in rates)
    assert "NVIDIA GeForce RTX 3090" in [g for g, _ in asr]  # ASR boleh 3090
    assert config.PROBE_TERMINATE_BUDGET_SECONDS == 60


def test_cost_log_written():
    lines = [json.loads(l) for l in open(db.config.COST_LOG) if l.strip()]
    assert any(l["app"] == "ytclip" and l["status"] == "success" for l in lines)
