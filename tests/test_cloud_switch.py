"""Saklar render cloud per project."""
from app import config


def test_project_baru_jawab_mati_dan_terdaftar(http):
    r = http.get("/projects/proj-baru/cloud")
    assert r.status_code == 200
    assert r.json()["cloud"] is False and r.json()["registered_now"] is True
    assert http.get("/projects/proj-baru/cloud").json()["registered_now"] is False
    rows = {p["app"]: p for p in http.get("/api/dashboard").json()["projects"]}
    assert rows["proj-baru"]["cloud"] is False and rows["proj-baru"]["week"] == 0
    assert rows["proj-baru"]["last_check_at"]


def test_saklar_nyala_mati(http):
    assert http.post("/projects/story-ai/cloud", json={"cloud": True}).json()["cloud"] is True
    assert http.get("/projects/story-ai/cloud").json()["cloud"] is True
    rows = {p["app"]: p for p in http.get("/api/dashboard").json()["projects"]}
    assert rows["story-ai"]["cloud"] is True
    assert http.post("/projects/story-ai/cloud", json={"cloud": False}).json()["cloud"] is False
    assert http.get("/projects/story-ai/cloud").json()["cloud"] is False


def test_saklar_input_salah(http):
    assert http.post("/projects/x/cloud", json={"cloud": "ya"}).status_code == 400
    assert http.get("/projects/..%2Fetc/cloud").status_code in (400, 404)
    assert http.get("/projects/" + "a" * 65 + "/cloud").status_code == 400


def test_baca_saklar_butuh_kunci(http, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "rahasia")
    assert http.get("/projects/kunci/cloud").status_code == 401
    r = http.get("/projects/kunci/cloud", headers={"x-api-key": "rahasia"})
    assert r.status_code == 200 and r.json()["cloud"] is False
