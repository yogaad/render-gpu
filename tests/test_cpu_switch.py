"""Saklar GPU / CPU only per project: CPU = endpoint CPU project itu, GPU = endpoint GPU."""
from app import config, db, service
from conftest import wait_job
from helpers import make_bundle


def _send(http, app):
    r = http.post("/jobs/bundle", headers={"x-app": app}, data={"command": "bash render.sh"},
                  files={"file": ("p.tar.gz", make_bundle("mkdir out; echo 1 > out/a"))})
    return r.json()["id"]


def _setup(monkeypatch):
    monkeypatch.setattr(config, "ENDPOINT_ID", "ep-gpu")
    monkeypatch.setattr(config, "ENDPOINTS", {})
    monkeypatch.setattr(config, "CPU_ENDPOINT_ID", "")
    monkeypatch.setattr(config, "CPU_ENDPOINTS", {"orbquoted": "ep-cpu"})


def test_default_cpu_kalau_ada_endpoint_cpu(http, monkeypatch):
    _setup(monkeypatch)
    v = http.get("/projects/orbquoted/cloud").json()
    assert v["cpu"] is True and v["cpu_available"] is True
    jid = _send(http, "orbquoted")
    assert wait_job(http, jid)["status"] == "done"
    j = db.get_job(jid)
    assert j["endpoint_id"] == "ep-cpu" and j["gpu"] == "CPU"
    # biaya pakai tarif CPU, bukan tarif GPU tertinggi
    assert service.rate_for("CPU") == config.CPU_RATE_USD_HR
    assert not service.is_fallback("CPU")


def test_saklar_ke_gpu_dan_balik(http, monkeypatch):
    _setup(monkeypatch)
    r = http.post("/projects/orbquoted/cpu", json={"cpu": False})
    assert r.status_code == 200 and r.json()["cpu"] is False
    jid = _send(http, "orbquoted")
    assert wait_job(http, jid)["status"] == "done"
    assert db.get_job(jid)["endpoint_id"] == "ep-gpu"
    assert http.post("/projects/orbquoted/cpu", json={"cpu": True}).json()["cpu"] is True
    row = [p for p in http.get("/api/dashboard").json()["projects"] if p["app"] == "orbquoted"][0]
    assert row["cpu"] is True and row["cpu_available"] is True


def test_project_tanpa_endpoint_cpu_tetap_gpu(http, monkeypatch):
    _setup(monkeypatch)
    r = http.post("/projects/story-ai/cpu", json={"cpu": True})
    assert r.status_code == 409
    assert http.post("/projects/story-ai/cpu", json={"cpu": False}).status_code == 200
    jid = _send(http, "story-ai")
    assert wait_job(http, jid)["status"] == "done"
    assert db.get_job(jid)["endpoint_id"] == "ep-gpu"
    v = http.get("/projects/story-ai/cloud").json()
    assert v["cpu"] is False and v["cpu_available"] is False


def test_input_salah(http, monkeypatch):
    _setup(monkeypatch)
    assert http.post("/projects/orbquoted/cpu", json={"cpu": "ya"}).status_code == 400
    setup = http.get("/api/dashboard").json()["setup"]
    assert setup["cpu_endpoints"] == {"orbquoted": "ep-cpu"}
