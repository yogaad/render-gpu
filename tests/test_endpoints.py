"""Endpoint RunPod per project (RG_ENDPOINTS): tiap project bisa pakai image sendiri."""
from app import config, db
from conftest import wait_job
from helpers import make_bundle


def test_endpoint_per_project(http, monkeypatch):
    monkeypatch.setattr(config, "ENDPOINT_ID", "ep-umum")
    monkeypatch.setattr(config, "ENDPOINTS", {"story-ai": "ep-story"})
    assert config.endpoint_for("story-ai") == "ep-story"
    assert config.endpoint_for("lain") == "ep-umum"
    ids = {}
    for app in ("story-ai", "lain"):
        r = http.post("/jobs/bundle", headers={"x-app": app}, data={"command": "bash render.sh"},
                      files={"file": ("p.tar.gz", make_bundle("mkdir out; echo 1 > out/a"))})
        ids[app] = r.json()["id"]
    for app, jid in ids.items():
        assert wait_job(http, jid)["status"] == "done"
    assert db.get_job(ids["story-ai"])["endpoint_id"] == "ep-story"
    assert db.get_job(ids["lain"])["endpoint_id"] == "ep-umum"
    setup = http.get("/api/dashboard").json()["setup"]
    assert setup["endpoints"] == {"default": "ep-umum", "story-ai": "ep-story"}
