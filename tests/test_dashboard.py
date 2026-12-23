import tarfile

from app import config, service
from conftest import wait_job
from helpers import make_bundle


def test_fallback_gpu_terlihat_di_dashboard(http):
    tar = config.DATA_DIR / "fb.tar.gz"
    tar.write_bytes(make_bundle("mkdir out; echo x > out/a.txt"))
    r = http.post("/jobs", headers={"x-app": "mystery"},
                  json={"kind": "bundle", "label": "ep06", "material_path": str(tar),
                        "params": {"command": "bash render.sh",
                                   "_mock_gpu": "NVIDIA GeForce RTX 4090"}})
    assert r.status_code == 201, r.text
    job = wait_job(http, r.json()["id"])
    assert job["status"] == "done" and job["gpu"] == "NVIDIA GeForce RTX 4090"

    d = http.get("/api/dashboard").json()
    row = next(j for j in d["jobs"] if j["id"] == job["id"])
    assert row["fallback"] is True and row["outputs"] == ["out__a.txt"]
    assert any(p["app"] == "mystery" and p["today"] >= 1 for p in d["projects"])
    assert any(g["gpu"] == "NVIDIA GeForce RTX 4090" and g["fallback"] for g in d["gpus"])
    assert d["totals"]["done_today"] >= 1 and d["balance"]["usd"] == 9.0
    assert len(d["days"]) == 7


def test_halaman_dashboard(http):
    r = http.get("/")
    assert r.status_code == 200 and "Ringkasan harian" in r.text and "Buka pengaturan" in r.text and "jobUsd" in r.text
    assert http.get("/health").json()["ok"] is True


def test_estimasi_dari_rata_rata_job_sebelumnya(http):
    r = http.post("/jobs/bundle", headers={"x-app": "estimasi"}, data={"command": "bash render.sh"},
                  files={"file": ("p.tar.gz", make_bundle("sleep 0.3; mkdir out; echo 1 > out/a"))})
    wait_job(http, r.json()["id"])
    r = http.post("/jobs/bundle", headers={"x-app": "estimasi"}, data={"command": "bash render.sh"},
                  files={"file": ("p.tar.gz", make_bundle("sleep 0.3; mkdir out; echo 1 > out/a"))})
    assert http.get(f"/jobs/{r.json()['id']}").json()["est_s"] is not None
    wait_job(http, r.json()["id"])


def test_fallback_flag():
    # GPU murah (16 GB, 24 GB) bukan fallback; 4090, A40, A6000 = fallback (mahal)
    assert service.is_fallback("NVIDIA GeForce RTX 3090") is False
    assert service.is_fallback("NVIDIA L4") is False
    assert service.is_fallback("NVIDIA RTX 4000 Ada Generation") is False
    assert service.is_fallback("NVIDIA RTX A4000") is False
    assert service.is_fallback("NVIDIA GeForce RTX 4090") is True
    assert service.is_fallback("NVIDIA A40") is True
    assert service.is_fallback("NVIDIA RTX A6000") is True
    assert service.is_fallback(None) is False


def test_tarif_per_gpu():
    assert service.rate_for("NVIDIA GeForce RTX 4090") == 1.34
    assert service.rate_for("NVIDIA A40") == 1.22
    assert service.rate_for("NVIDIA RTX A6000") == 1.22
    assert service.rate_for("NVIDIA GeForce RTX 3090") == 0.75
    assert service.rate_for("NVIDIA RTX 4000 Ada Generation") == 0.58
    assert service.rate_for("NVIDIA RTX A4000") == 0.58     # bukan ketukar dengan "RTX 4000 Ada"
    assert service.rate_for("NVIDIA RTX A4500") == 0.58
    assert service.rate_for("GPU aneh") == config.GPU_RATE_USD_HR
    assert service.rate_for(None) == config.GPU_RATE_USD_HR
    assert service.cost_of(3600 - config.IDLE_TIMEOUT_S, "NVIDIA RTX A4000") == 0.58


def test_biaya_dan_batas_waktu():
    assert service.cost_of(3600 - config.IDLE_TIMEOUT_S) == config.GPU_RATE_USD_HR
    # batas waktu eksekusi setara batas biaya per job
    assert abs(service.cost_of(service.max_exec_s()) - config.MAX_JOB_USD) < 0.001


def test_bundel_dengan_path_keluar_ditolak(tmp_path):
    from worker import handler
    handler.on_progress = lambda payload: None
    evil = tmp_path / "evil.tar.gz"
    with tarfile.open(evil, "w:gz") as tar:
        f = tmp_path / "x"
        f.write_text("x")
        tar.add(f, arcname="../../keluar.txt")
    out = handler.handler({"id": "t", "input": {"kind": "bundle", "params": {"command": "true"},
                                                "material_url": evil.as_uri(),
                                                "material_name": "evil.tar.gz"}})
    assert "error" in out
    assert not (tmp_path.parent / "keluar.txt").exists()


def test_job_tanpa_status_ditutup(monkeypatch):
    import time
    from app import db
    jid = db.new_job("hilang", "bundle")
    db.update_job(jid, status="running", runpod_id="tidak-ada",
                  started_at=time.time() - service.max_exec_s() - 7200)
    service.poll(db.get_job(jid))
    job = db.get_job(jid)
    assert job["status"] == "failed" and "status job hilang" in job["error"]
