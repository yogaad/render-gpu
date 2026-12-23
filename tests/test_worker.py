import base64
import hashlib
import pytest
import time
import sys
from pathlib import Path

from helpers import make_bundle

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))


@pytest.mark.parametrize('command', ['sleep 5', 'printf partial; sleep 5 & wait', 'exec >/dev/null 2>&1; sleep 5'])
def test_timeout_without_log(tmp_path, monkeypatch, command):
    from worker import handler
    monkeypatch.setattr(handler, 'nvenc_ok', lambda: False)
    monkeypatch.setattr(handler, 'report', lambda *args: None)
    start = time.monotonic()
    with pytest.raises(RuntimeError, match='timeout_s'):
        handler.run_bundle({}, tmp_path, None, dict(command=command, timeout_s=0.25))
    assert time.monotonic() - start < 2


def test_bahan_dan_hasil_inline_tanpa_server():
    from worker import handler
    handler.on_progress = lambda payload: None
    raw = make_bundle("mkdir out; printf halo > out/a.txt")
    out = handler.handler({"id": "t", "input": {
        "kind": "bundle", "material_name": "b.tar.gz",
        "material_b64": base64.b64encode(raw).decode(),
        "params": {"command": "bash render.sh"}}})
    assert out["ok"] and out["outputs"][0]["file"] == "out__a.txt"
    assert base64.b64decode(out["outputs"][0]["b64"]) == b"halo"


def test_bundel_runpod_job_buang_folder_dan_path(tmp_path):
    import io
    import tarfile
    import runpod_job
    for rel in ("src/a.py", ".git/x", "fonts/besar.ttf", "fonts/kecil.otf", "input/part1.mov"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x")
    raw = runpod_job.bundle(tmp_path, [".git", "fonts/besar.ttf", "input/part1.mov"])
    names = tarfile.open(fileobj=io.BytesIO(raw)).getnames()
    assert "src/a.py" in names and "fonts/kecil.otf" in names
    assert not any(n.startswith((".git", "fonts/besar", "input/part1")) for n in names)


def test_perintah_tanpa_bundel():
    from worker import handler
    handler.on_progress = lambda payload: None
    out = handler.handler({"id": "t", "input": {"kind": "bundle", "params": {
        "command": "mkdir out && ffmpeg -v error -f lavfi -i testsrc=d=1:s=160x90 out/t.mp4",
        "outputs": ["out/t.mp4"]}}})
    assert out["ok"] and out["outputs"][0]["bytes"] > 0 and out["outputs"][0]["b64"]
    video = out['outputs'][0]
    assert video['sha256'] == hashlib.sha256(base64.b64decode(video['b64'])).hexdigest()


def test_progress_terakhir_terkirim_sebelum_return(monkeypatch):
    """Progress lambat tidak boleh nyusul hasil akhir (bug status macet IN_PROGRESS)."""
    import time
    import types
    from worker import handler
    sent = []

    def lambat(job, payload):
        time.sleep(0.3)
        sent.append(payload["note"])

    mod = types.ModuleType("rp_progress")
    mod._thread_target = lambat
    for name in ("runpod", "runpod.serverless", "runpod.serverless.modules"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "runpod.serverless.modules.rp_progress", mod)
    monkeypatch.setattr(handler, "on_progress", None)
    out = handler.handler({"id": "p1", "input": {"kind": "bundle", "params": {
        "command": "mkdir out && printf x > out/a.txt", "outputs": ["out/a.txt"]}}})
    assert out["ok"]
    assert sent and sent[-1] == "unggah hasil"      # sudah terkirim saat handler return
    assert "p1" not in handler._senders


def test_perintah_dapat_rg_vcodec(monkeypatch):
    """NVENC bisa ditolak driver RunPod; perintah bundel dapat RG_NVENC/RG_VCODEC."""
    from worker import handler
    handler.on_progress = lambda payload: None
    monkeypatch.setenv("RG_FAKE_GPU", "NVIDIA GeForce RTX 4090")
    for nv, codec in (("0", "libx264"), ("1", "h264_nvenc")):
        monkeypatch.setenv("RG_FAKE_NVENC", nv)
        out = handler.handler({"id": "t", "input": {"kind": "bundle", "params": {
            "command": 'mkdir out && printf "$RG_NVENC $RG_VCODEC" > out/e.txt',
            "outputs": ["out/e.txt"]}}})
        assert base64.b64decode(out["outputs"][0]["b64"]).decode() == f"{nv} {codec}"
        assert out["nvenc"] is (nv == "1")
