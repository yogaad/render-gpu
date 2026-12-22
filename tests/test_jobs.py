"""Alur end-to-end lewat HTTP: server asli + worker handler asli (RunPod mock)."""
import time

from app import config, db
from conftest import HOSTDATA, wait_job
from helpers import duration, make_bundle, make_video

SCRIPT_OK = """set -e
echo "RG_PROGRESS 0.5 setengah jalan"
mkdir -p out
echo "video palsu" > out/hasil.mp4
echo "thumb" > out/thumb.png
"""


def _bundle(http, script, app="samurai3d", label="ep02", **form):
    data = {"command": "bash render.sh", "label": label, **form}
    r = http.post("/jobs/bundle", headers={"x-app": app}, data=data,
                  files={"file": ("project.tar.gz", make_bundle(script), "application/gzip")})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_bundle_selesai_dan_hasil_bisa_diunduh(http):
    jid = _bundle(http, SCRIPT_OK)
    job = wait_job(http, jid)
    assert job["status"] == "done", job
    files = {o["file"] for o in job["result"]["outputs"]}
    assert files == {"out__hasil.mp4", "out__thumb.png"}
    assert job["gpu"] == "Mock GPU"
    assert job["cost_usd"] > 0 and job["exec_s"] is not None
    r = http.get(f"/jobs/{jid}/files/out__hasil.mp4")
    assert r.status_code == 200 and r.text == "video palsu\n"
    # token bahan & unggah dicabut setelah job selesai
    assert not db._all("SELECT * FROM tokens WHERE job_id=?", (jid,))


def test_bundle_gagal_lalu_ulangi(http):
    jid = _bundle(http, "echo rusak; exit 3", label="gagal")
    job = wait_job(http, jid)
    assert job["status"] == "failed"
    assert "kode 3" in job["error"] and "rusak" in job["error"]
    r = http.post(f"/jobs/{jid}/retry")
    assert r.status_code == 201, r.text
    retry = wait_job(http, r.json()["id"])
    assert retry["status"] == "failed" and retry["label"] == "gagal"


def test_bundle_tanpa_file_hasil_gagal(http):
    job = wait_job(http, _bundle(http, "echo tidak bikin apa-apa"))
    assert job["status"] == "failed" and "tidak ada file hasil" in job["error"]


def test_render_ytclip_crop_subtitle(http):
    make_video(HOSTDATA / "src.mp4", seconds=5)
    body = {"app": "ytclip", "kind": "render", "material_path": "/hostdata/src.mp4",
            "params": {"clips": [{"start": 1.0, "end": 3.0, "output": "klip-1.mp4",
                                  "srt": "1\n00:00:00,000 --> 00:00:01,500\nhalo\n"}]}}
    r = http.post("/jobs", json=body, headers={"x-batch-id": "b1"})
    assert r.status_code == 201, r.text
    job = wait_job(http, r.json()["id"], timeout=120)
    assert job["status"] == "done", job
    assert job["batch_id"] == "b1"
    out = job["result"]["outputs"][0]
    assert out["file"] == "klip-1.mp4" and out["nvenc"] is False   # tanpa GPU -> libx264
    path = config.RESULTS_DIR / job["id"] / "klip-1.mp4"
    assert abs(duration(path) - 2.0) < 0.3


def test_bahan_di_luar_folder_izin_ditolak(http):
    r = http.post("/jobs", json={"kind": "render", "material_path": "/etc/hostname",
                                 "params": {"clips": []}})
    assert r.status_code == 400 and "di luar folder" in r.json()["detail"]


def test_bahan_bukan_video_ditolak(http):
    (HOSTDATA / "bukan.mp4").write_text("teks")
    r = http.post("/jobs", json={"kind": "render", "material_path": "/hostdata/bukan.mp4",
                                 "params": {"clips": [{"start": 0, "end": 1}]}})
    assert r.status_code == 400


def test_batal_saat_jalan(http):
    jid = _bundle(http, "sleep 4; mkdir out; echo x > out/a.txt", label="lama")
    end = time.time() + 20
    while http.get(f"/jobs/{jid}").json()["status"] != "running" and time.time() < end:
        time.sleep(0.1)
    r = http.post(f"/jobs/{jid}/cancel", headers={"x-app": "samurai3d"})
    assert r.status_code in (200, 202)
    assert wait_job(http, jid)["status"] == "cancelled"


def test_batal_dari_project_lain_ditolak(http):
    jid = _bundle(http, SCRIPT_OK)
    assert http.post(f"/jobs/{jid}/cancel", headers={"x-app": "orbquoted"}).status_code == 403
    wait_job(http, jid)


def test_batas_biaya_harian(http, monkeypatch):
    monkeypatch.setattr(config, "MAX_DAY_USD", 0.0)
    job = wait_job(http, _bundle(http, SCRIPT_OK, label="kena-batas"))
    assert job["status"] == "fallback" and "batas biaya harian" in job["error"]


def test_asr_nonaktif(http):
    r = http.post("/v1/audio/transcriptions", files={"file": ("a.flac", b"x")})
    assert r.status_code == 503


def test_kunci_api(http, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "rahasia")
    r = http.post("/jobs/bundle", data={"command": "x"},
                  files={"file": ("p.tar.gz", b"x")})
    assert r.status_code == 401
    r = http.post("/jobs/bundle", data={"command": "bash render.sh"},
                  headers={"authorization": "Bearer rahasia", "x-app": "story-ai"},
                  files={"file": ("p.tar.gz", make_bundle(SCRIPT_OK))})
    assert r.status_code == 201
    wait_job(http, r.json()["id"])
