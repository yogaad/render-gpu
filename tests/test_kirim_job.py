"""scripts/kirim_job.py ujung ke ujung lawan server tes: saklar + catatan log."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "kirim_job.py"


def _run(base, *args):
    return subprocess.run([sys.executable, str(SCRIPT), "--server", base, *args],
                          capture_output=True, text=True, timeout=120)


def test_saklar_mati_tidak_kirim(base, http, tmp_path):
    (tmp_path / "p").mkdir()
    assert http.post("/projects/kj-mati/cloud", json={"cloud": False}).status_code == 200
    r = _run(base, "--app", "kj-mati", "--dir", str(tmp_path / "p"), "--command", "true",
             "--cloud-check")
    assert r.returncode == 3 and "tidak kirim" in r.stderr
    r = _run("http://127.0.0.1:9", "--app", "kj-mati", "--dir", str(tmp_path / "p"),
             "--command", "true", "--cloud-check")
    assert r.returncode == 3


def test_saklar_nyala_kirim_dan_catat(base, http, tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "render.sh").write_text("mkdir -p out; echo halo > out/a.txt\n")
    assert http.post("/projects/kj-nyala/cloud", json={"cloud": True}).status_code == 200
    log = tmp_path / "log.jsonl"
    r = _run(base, "--app", "kj-nyala", "--label", "tes", "--dir", str(proj),
             "--command", "bash render.sh", "--outputs", "out/a.txt", "--cloud-check",
             "--log", str(log), "--download", str(tmp_path / "hasil"))
    assert r.returncode == 0, r.stderr
    rec = json.loads(log.read_text())
    assert rec["status"] == "done" and rec["app"] == "kj-nyala" and rec["outputs"] == ["out__a.txt"]
    assert rec["exec_s"] is not None and "nvenc" in rec
    assert (tmp_path / "hasil" / "out__a.txt").read_text().strip() == "halo"
