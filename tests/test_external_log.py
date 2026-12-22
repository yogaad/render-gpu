"""Log job RunPod dari luar server (GitHub Actions / runpod_job.py) masuk dashboard."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))


def _rec(**kw):
    rec = {"app": "story-ai", "label": "part2", "runpod_id": "rp-1", "status": "done",
           "submitted_at": time.time() - 120, "delay_s": 64.0, "exec_s": 90.5,
           "gpu": "NVIDIA GeForce RTX 4090", "nvenc": False, "cost_usd": 0.0355,
           "outputs": ["output__part2_R2_v2.mp4"]}
    rec.update(kw)
    return rec


def test_job_luar_tercatat_dan_tidak_dobel(http):
    r = http.post("/jobs/external", json=_rec())
    assert r.status_code == 201 and r.json()["new"] is True
    r2 = http.post("/jobs/external", json=_rec(cost_usd=0.04))       # kirim ulang = update
    assert r2.json() == {"id": r.json()["id"], "new": False}
    d = http.get("/api/dashboard").json()
    row = next(j for j in d["jobs"] if j["id"] == r.json()["id"])
    assert row["source"] == "external" and row["nvenc"] is False and row["cost_usd"] == 0.04
    assert row["delay_s"] == 64.0 and row["exec_s"] == 90.5
    today = d["days"][-1]
    assert today["jobs"] >= 1 and today["libx264_jobs"] >= 1 and today["avg_exec_s"]


def test_job_luar_validasi(http):
    assert http.post("/jobs/external", json={"app": "x"}).status_code == 400
    assert http.post("/jobs/external", json=_rec(status="aneh")).status_code == 400
    assert http.post("/jobs/external", json=_rec(app="../x")).status_code == 400


def test_periode_down_digabung(http):
    t = time.time() - 3000
    http.post("/jobs/external", json=_rec(runpod_id="rp-down-1", status="timeout", gpu=None,
                                          exec_s=None, delay_s=900, submitted_at=t,
                                          error="antre 900 dtk tanpa dapat GPU"))
    http.post("/jobs/external", json=_rec(runpod_id="rp-down-2", delay_s=700,
                                          submitted_at=t + 600))
    days = http.get("/api/dashboard").json()["days"]       # bisa terbelah di pergantian hari WIB
    assert sum(d["failed"] for d in days) >= 1
    assert sum(d["down_minutes"] for d in days) >= 21      # 900 s + 700 s, tumpang tindih


def test_down_periods_unit():
    from app.dashboard import down_periods
    j = lambda c, d, status="done", gpu="g", ex=10: {"created_at": c, "delay_s": d, "status": status,
                                                     "gpu": gpu, "exec_s": ex, "finished_at": None}
    jobs = [j(1000, 900), j(1600, 700), j(5000, 30),
            j(9000, None, "failed", None, None) | {"finished_at": 9300}]
    out = down_periods(jobs, 0, 86400)
    assert out == [{"from": 1000, "to": 2300, "minutes": 21.7},
                   {"from": 9000, "to": 9300, "minutes": 5.0}]
    assert down_periods(jobs, 0, 1500)[0]["to"] == 1500      # dipotong di batas hari


def test_runpod_job_biaya_dan_kirim_ulang(base, tmp_path, monkeypatch):
    import runpod_job
    assert runpod_job.cost_of(90, "NVIDIA GeForce RTX 4090") == round(95 * 1.34 / 3600, 5)
    assert runpod_job.cost_of(90, "NVIDIA RTX A4000") == round(95 * 0.58 / 3600, 5)
    assert runpod_job.cost_of(0, None) == 0.0
    log = tmp_path / "runpod-log.jsonl"
    log.write_text(json.dumps(_rec(runpod_id="rp-resend", sent=False)) + "\n")
    monkeypatch.setenv("RENDER_GPU_URL", base)
    monkeypatch.setenv("RG_API_KEY", "x")
    assert runpod_job.resend(str(log)) == 0
    assert json.loads(log.read_text())["sent"] is True


def test_runpod_job_saklar_mati_tidak_kirim(base, monkeypatch):
    import runpod_job
    monkeypatch.setenv("RENDER_GPU_URL", base)
    monkeypatch.setenv("RG_API_KEY", "x")
    assert runpod_job.cloud_on("app-baru-actions") is True          # project baru = nyala untuk job pertama
    import httpx
    httpx.post(f"{base}/projects/app-baru-actions/cloud", json={"cloud": False})
    assert runpod_job.cloud_on("app-baru-actions") is False
    monkeypatch.setenv("RENDER_GPU_URL", "http://127.0.0.1:9")      # server mati
    assert runpod_job.cloud_on("app-baru-actions") is None
    monkeypatch.setattr(sys, "argv", ["runpod_job.py", "--cloud-check", "--app", "x"])
    assert runpod_job.main() == runpod_job.EXIT_SKIPPED
