import base64
import sys
from pathlib import Path

from helpers import make_bundle

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))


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


def test_bundel_tes_endpoint_buang_folder_dan_path(tmp_path):
    import io
    import tarfile
    import tes_endpoint
    for rel in ("src/a.py", ".git/x", "fonts/besar.ttf", "fonts/kecil.otf", "input/part1.mov"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x")
    raw = tes_endpoint.bundle(tmp_path, [".git", "fonts/besar.ttf", "input/part1.mov"])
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
