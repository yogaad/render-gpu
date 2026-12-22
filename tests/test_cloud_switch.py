"""Saklar render cloud per project."""
from app import config


def test_project_baru_nyala_untuk_job_pertama_dan_terdaftar(http):
    r = http.get("/projects/proj-baru/cloud")
    assert r.status_code == 200
    j = r.json()
    assert j["cloud"] is True and j["first_auto"] is True and j["registered_now"] is True
    assert http.get("/projects/proj-baru/cloud").json()["registered_now"] is False
    rows = {p["app"]: p for p in http.get("/api/dashboard").json()["projects"]}
    assert rows["proj-baru"]["cloud"] is True and rows["proj-baru"]["week"] == 0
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
    assert r.status_code == 200 and r.json()["cloud"] is True


def test_saklar_mati_sendiri_setelah_job_pertama(http):
    from conftest import wait_job
    from helpers import make_bundle
    assert http.get("/projects/pertama/cloud").json()["cloud"] is True
    r = http.post("/jobs/bundle", headers={"x-app": "pertama"}, data={"command": "bash render.sh"},
                  files={"file": ("p.tar.gz", make_bundle("mkdir out; echo 1 > out/a"))})
    assert wait_job(http, r.json()["id"])["status"] == "done"
    j = http.get("/projects/pertama/cloud").json()
    assert j["cloud"] is False and j["first_auto"] is False
    # setelah itu pemilik yang atur, dan job berikutnya tidak mematikan lagi
    http.post("/projects/pertama/cloud", json={"cloud": True})
    r = http.post("/jobs/bundle", headers={"x-app": "pertama"}, data={"command": "bash render.sh"},
                  files={"file": ("p.tar.gz", make_bundle("mkdir out; echo 1 > out/a"))})
    wait_job(http, r.json()["id"])
    assert http.get("/projects/pertama/cloud").json()["cloud"] is True


def test_job_gagal_tidak_mematikan_saklar_pertama(http):
    from conftest import wait_job
    from helpers import make_bundle
    http.get("/projects/pertama-gagal/cloud")
    r = http.post("/jobs/bundle", headers={"x-app": "pertama-gagal"}, data={"command": "bash render.sh"},
                  files={"file": ("p.tar.gz", make_bundle("exit 3"))})
    assert wait_job(http, r.json()["id"])["status"] in ("failed", "fallback")
    assert http.get("/projects/pertama-gagal/cloud").json()["cloud"] is True


def test_job_luar_selesai_mematikan_saklar_pertama(http):
    import time
    http.get("/projects/pertama-luar/cloud")
    r = http.post("/jobs/external", json={"app": "pertama-luar", "runpod_id": "ext-first-1", "status": "done",
                                          "submitted_at": time.time() - 30, "delay_s": 5, "exec_s": 10})
    assert r.status_code == 201, r.text
    assert http.get("/projects/pertama-luar/cloud").json()["cloud"] is False


def test_saklar_manual_membatalkan_otomatis(http):
    http.get("/projects/manual-dulu/cloud")
    http.post("/projects/manual-dulu/cloud", json={"cloud": True})
    assert http.get("/projects/manual-dulu/cloud").json()["first_auto"] is False
