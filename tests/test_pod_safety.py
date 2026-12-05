"""Tes paket pengaman pod + jalur transfer (keputusan mas, 2026-12-06):

1. Batas umur pod 15 menit: budget job dispatcher dipotong ke POD_MAX_SECONDS
   walau pagu biaya masih longgar; pagu biaya yang lebih kecil tetap menang.
2. Watchdog dalam pod terpasang benar: skrip DELETE pod sendiri lewat API,
   entrypoint menjalankannya, dispatcher meneruskan key + batas ke env pod.
3. Unggah hasil dari pod: protokol chunk + RESUME di sisi server (offset
   dikueri, potongan salah offset ditolak 409, file utuh terakit kembali,
   token tidak hangus di tengah unggahan).
4. X-Accel-Redirect: dispatcher memeriksa token lalu membalas header ke
   lokasi internal nginx dengan path HOST file asli (tanpa isi file lewat
   Python); token tidak valid tetap 404.
5. Worker pod model baru: tidak ada do_proses, render memakai koordinat
   crop dari server + irisan SRT per klip, konstanta preview cadangan ada.
"""
import importlib.util
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dispatcher import config, db
from dispatcher.main import app

ROOT = Path(__file__).resolve().parent.parent


# ---------------- 1. batas umur pod ----------------

def test_job_budget_capped_at_15_minutes(monkeypatch):
    from dispatcher import service

    class FakeSession:
        rate = 0.16  # A5000: pagu $0,50 -> 11.250 dtk, jauh di atas cap

    monkeypatch.setattr(config, "POD_MAX_SECONDS", 900)
    monkeypatch.setattr(config, "MAX_JOB_USD", 0.50)
    assert service._job_budget_s(FakeSession()) == 900, \
        "budget job wajib dipotong ke batas umur pod 15 menit"
    monkeypatch.setattr(config, "MAX_JOB_USD", 0.01)  # pagu biaya -> 225 dtk
    assert service._job_budget_s(FakeSession()) == pytest.approx(225.0), \
        "pagu biaya yang lebih kecil dari cap tetap yang berlaku"


# ---------------- 2. watchdog + uploader terpasang ----------------

def test_watchdog_and_uploader_wiring():
    wd = (ROOT / "pod_image" / "watchdog.sh").read_text()
    assert "api.runpod.io/v2/pods" in wd and "DELETE" in wd
    assert "RG_POD_MAX_SECONDS" in wd and "RUNPOD_POD_ID" in wd
    ep = (ROOT / "pod_image" / "entrypoint.sh").read_text()
    assert "watchdog.sh" in ep, "entrypoint wajib menyalakan watchdog"
    up = (ROOT / "pod_image" / "uploader.py").read_text()
    assert "LOCK_EX" in up, "uploader wajib satu proses per job (flock)"
    assert "X-Chunk-Offset" in up and "server_offset" in up, \
        "uploader wajib resume dari offset server"
    rp = (ROOT / "dispatcher" / "runpod.py").read_text()
    assert '"RUNPOD_API_KEY"' in rp and '"RG_POD_MAX_SECONDS"' in rp, \
        "dispatcher wajib meneruskan key + batas umur sebagai env sesi pod"


# ---------------- 3. unggah chunk + resume ----------------

def test_chunked_upload_resume(tmp_path):
    dest_dir = tmp_path / "hasil-job"
    dest_dir.mkdir()
    token = db.create_token("jobup1", str(dest_dir), "upload")
    payload = b"A" * 100 + b"B" * 50
    hdr = lambda off: {"X-File-Name": "clip.mp4", "X-Chunk-Offset": str(off),
                       "X-File-Size": str(len(payload))}
    with TestClient(app) as c:
        r = c.get(f"/f/{token}", params={"name": "clip.mp4"})
        assert r.json() == {"name": "clip.mp4", "offset": 0, "complete": False}
        r = c.post(f"/f/{token}", content=payload[:100], headers=hdr(0))
        assert r.json()["offset"] == 100 and r.json()["complete"] is False
        # Potongan dengan offset basi (pengunggah mengira mulai dari 0) -> 409
        r = c.post(f"/f/{token}", content=payload[:100], headers=hdr(0))
        assert r.status_code == 409 and r.json()["offset"] == 100
        # Simulasi putus lalu RESUME: kueri offset, lanjutkan dari sana
        r = c.get(f"/f/{token}", params={"name": "clip.mp4"})
        assert r.json()["offset"] == 100
        r = c.post(f"/f/{token}", content=payload[100:], headers=hdr(100))
        assert r.json()["complete"] is True
        r = c.get(f"/f/{token}", params={"name": "clip.mp4"})
        assert r.json()["complete"] is True
    assert (dest_dir / "clip.mp4").read_bytes() == payload
    assert not (dest_dir / "clip.mp4.part").exists(), ".part wajib jadi file final"
    assert db.resolve_token(token) is not None, \
        "token unggah tidak hangus di tengah job (dicabut saat cleanup)"


# ---------------- 4. X-Accel-Redirect ----------------

def test_xaccel_redirect_after_token_check(tmp_path, monkeypatch):
    yt = tmp_path / "ytclip-data"
    (yt / "projects" / "p1").mkdir(parents=True)
    src = yt / "projects" / "p1" / "source.mp4"
    src.write_bytes(b"video-untuk-accel")
    monkeypatch.setattr(config, "YTCLIP_DATA_DIR", yt)
    monkeypatch.setattr(config, "DOWNLOAD_MODE", "xaccel")
    monkeypatch.setattr(config, "HOST_PATH_MAP",
                        [(str(yt), "/opt/ytclip-v2/data")])
    token = db.create_token("jobaccel", str(src), "download")
    with TestClient(app) as c:
        r = c.get(f"/f/{token}")
        assert r.status_code == 200
        assert r.headers.get("x-accel-redirect") == \
            "/__rg_internal/opt/ytclip-v2/data/projects/p1/source.mp4", \
            "nginx harus menunjuk path HOST dari file ASLI yang sama"
        assert r.content == b"", "byte file tidak boleh lewat Python pada mode xaccel"
        assert c.get("/f/token-ngawur").status_code == 404, \
            "pemeriksaan token tetap gerbang sebelum redirect"


# ---------------- 5. worker pod model baru ----------------

def _load_pod_worker():
    spec = importlib.util.spec_from_file_location(
        "pod_worker", ROOT / "pod_image" / "pod_worker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pod_worker_new_job_model(tmp_path, monkeypatch):
    pw = _load_pod_worker()
    assert not hasattr(pw, "do_proses"), "job 'proses' sudah pensiun dari worker"
    # Aturan cadangan preview (bukan pekerjaan pod saat ini): konstanta wajib.
    assert pw.PREVIEW_MAX_VIDEO_KBPS == 500 and pw.PREVIEW_AUDIO_KBPS == 64

    cmds = []
    argv_calls = []

    class R:
        returncode = 0
        stderr = ""
        stdout = ""

    def fake_sh(cmd, **kw):
        if isinstance(cmd, (list, tuple)):
            # Jalur argv (tanpa shell): elemen terakhir = file keluaran.
            argv_calls.append([str(c) for c in cmd])
            cmds.append(" ".join(str(c) for c in cmd))
            out = Path(cmd[-1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"fake")
            return R()
        cmds.append(cmd)
        quoted = re.findall(r'"([^"]+)"', cmd)
        if quoted:
            out = Path(quoted[-1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"fake")
        return R()

    monkeypatch.setattr(pw, "sh", fake_sh)
    src = tmp_path / "section.mp4"
    src.write_bytes(b"hq-section")
    job = {"kind": "render", "params": {"clips": [{
        "start": 10, "end": 20,
        "crop": {"x": 40, "y": 10, "w": 200, "h": 356},
        "srt": "1\n00:00:01,000 --> 00:00:02,000\nhalo dunia\n"}]}}
    res = pw.do_render(job, tmp_path, tmp_path / "out", {"section.mp4": src})
    assert res["outputs"][0]["nvenc"] is True
    joined = " ".join(cmds)
    assert "crop=200:356:40:10" in joined, \
        "crop wajib memakai koordinat dari server (w:h:x:y), bukan deteksi di pod"
    assert "subtitles=" in joined, "irisan SRT per klip wajib dibakar"
    # Regresi 2026-12-06: ffmpeg render WAJIB argv (tanpa shell) — lewat
    # shell, quote force_style termakan dan ffmpeg gagal
    # "No such filter: 'PrimaryColour'".
    vf_argv = [c for call in argv_calls for c in call if "subtitles=" in c]
    assert vf_argv and any("force_style='FontSize=" in c for c in vf_argv), \
        "filtergraph subtitle harus utuh (dengan quote force_style) dalam argv"
