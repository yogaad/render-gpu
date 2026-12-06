"""Tes aturan TANPA PENYALINAN file bahan (keputusan mas, 2026-12-06).

Yang dibuktikan:
1. Sumber di volume ytclip disajikan LANGSUNG dari path aslinya via token
   streaming — token menunjuk path asli, folder job tidak membengkak, dan
   file asli TIDAK dihapus saat pembersihan job (bahkan dengan flag
   cleanup_material sekalipun).
2. Hardlink gagal (EXDEV antar mount) -> lanjut streaming langsung dari
   path asli, BUKAN copy; folder job tidak bertambah besar.
3. Hardlink berhasil (satu filesystem) -> inode sama; menghapus link tidak
   menyentuh file asli.
4. Di semua jalur job (asr/render) tidak ada fungsi penyalinan file
   bahan yang terpanggil: shutil.copy* dipasang jebakan yang meledak bila
   tersentuh, dan snapshot folder job dibandingkan sebelum/sesudah.
"""
import errno
import json
import os
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dispatcher import config, db, materials, service
from dispatcher.main import app

from mediautil import av_bytes

PAYLOAD = av_bytes()  # media asli: validasi ffprobe dispatcher menuntut berkas sungguhan


@pytest.fixture(autouse=True)
def _no_copy(monkeypatch):
    """Jebakan: fungsi penyalinan apa pun yang terpanggil menggagalkan tes."""
    def boom(*a, **k):
        raise AssertionError("penyalinan file bahan terdeteksi — dilarang mas")

    for fn in ("copy", "copy2", "copyfile", "copytree"):
        monkeypatch.setattr(shutil, fn, boom)


@pytest.fixture
def ytclip_dir(tmp_path, monkeypatch):
    root = tmp_path / "ytclip-data"
    (root / "projects" / "p1").mkdir(parents=True)
    monkeypatch.setattr(config, "YTCLIP_DATA_DIR", root)
    monkeypatch.setattr(config, "YTCLIP_HOST_PREFIX", "/opt/ytclip-v2/data")
    return root


def _jobs_snapshot():
    root = Path(config.JOBS_DIR)
    return {str(p.relative_to(root)): p.stat().st_size
            for p in root.rglob("*") if p.is_file()}


def _wait_done(client, jid, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/jobs/{jid}")
        if r.json()["status"] in ("done", "failed", "fallback"):
            return r.json()
        time.sleep(0.3)
    raise AssertionError("job tidak selesai dalam batas waktu")


def test_ytclip_material_streams_direct_no_copy(ytclip_dir):
    src = ytclip_dir / "projects" / "p1" / "source.mp4"
    src.write_bytes(PAYLOAD)
    before = _jobs_snapshot()

    # Token unduhan (yang dibuat pod.py untuk pod) menunjuk PATH ASLI file.
    url = materials.download_url({"id": "jobstream1", "material_path": str(src)})
    token = url.rsplit("/", 1)[-1]
    rec = db.resolve_token(token)
    assert rec is not None and rec["path"] == str(src), \
        "token wajib menunjuk path asli di volume ytclip, bukan salinan di folder job"

    with TestClient(app) as c:
        r = c.get(f"/f/{token}")
        assert r.status_code == 200 and r.content == PAYLOAD

    assert _jobs_snapshot() == before, "folder job tidak boleh membengkak"
    assert src.read_bytes() == PAYLOAD


def test_ytclip_job_flow_keeps_source_all_kinds(ytclip_dir):
    src = ytclip_dir / "projects" / "p1" / "source.mp4"
    src.write_bytes(PAYLOAD)
    before = _jobs_snapshot()
    with TestClient(app) as c:
        for kind in ("asr", "render"):
            r = c.post("/jobs", json={"app": "ytclip", "kind": kind,
                                      "material_path": str(src),
                                      "params": {"language": "id"}})
            assert r.status_code == 201
            job = _wait_done(c, r.json()["id"])
            assert job["status"] == "done", f"job {kind} harus selesai (mock)"
            # Pembersihan berjalan tepat setelah status 'done' di _process;
            # panggil eksplisit sekali lagi (idempoten) agar pasti sudah lewat.
            service._cleanup_job_files(db.get_job(job["id"]))
    assert src.read_bytes() == PAYLOAD, "file asli di volume ytclip tidak boleh tersentuh"
    assert _jobs_snapshot() == before, "tidak boleh ada salinan bahan di folder job"


def test_cleanup_never_deletes_ytclip_source(ytclip_dir):
    src = ytclip_dir / "projects" / "p1" / "source.mp4"
    src.write_bytes(PAYLOAD)
    token = db.create_token("jobcleanup1", str(src), "download")
    job = {"id": "jobcleanup1", "material_path": str(src),
           "params_json": json.dumps({"cleanup_material": True})}
    service._cleanup_job_files(job)
    assert src.read_bytes() == PAYLOAD, \
        "dispatcher TIDAK PERNAH menghapus file asli di volume ytclip"
    assert db.resolve_token(token) is None, "token job tetap wajib dicabut"


def test_host_path_translated_to_container_path(ytclip_dir):
    src = ytclip_dir / "projects" / "p1" / "source.mp4"
    src.write_bytes(PAYLOAD)
    host_path = "/opt/ytclip-v2/data/projects/p1/source.mp4"
    assert materials.to_container_path(host_path) == src
    assert materials.is_ytclip_source(host_path)
    assert materials.classify(host_path) == "ytclip"
    assert materials.dispatcher_may_delete(host_path) is False
    with TestClient(app) as c:
        r = c.post("/jobs", json={"app": "ytclip", "kind": "render",
                                  "material_path": host_path,
                                  "params": {"language": "id"}})
        assert r.status_code == 201
        job = _wait_done(c, r.json()["id"])
        assert job["material_path"] == str(src), \
            "path host wajib disimpan sebagai path container aslinya"
        assert job["status"] == "done"
    assert src.read_bytes() == PAYLOAD


def test_hardlink_success_same_filesystem(tmp_path):
    src = tmp_path / "asal.mp4"
    src.write_bytes(PAYLOAD)
    dest_dir = tmp_path / "jobdir"
    out, mode = materials.try_hardlink(src, dest_dir)
    assert mode == "hardlink" and out == dest_dir / "asal.mp4"
    assert os.stat(out).st_ino == os.stat(src).st_ino, "hardlink = inode yang sama"
    out.unlink()
    assert src.read_bytes() == PAYLOAD, "menghapus link tidak menyentuh file asli"


def test_hardlink_exdev_falls_back_to_direct_streaming(ytclip_dir, monkeypatch, caplog):
    src = ytclip_dir / "projects" / "p1" / "source.mp4"
    src.write_bytes(PAYLOAD)

    def exdev(a, b):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", exdev)
    before = _jobs_snapshot()
    out, mode = materials.try_hardlink(src, Path(config.JOBS_DIR) / "jobexdev")
    assert mode == "direct" and out == src, \
        "hardlink gagal -> lanjut dari path asli, BUKAN copy"
    assert _jobs_snapshot() == before, "folder job tidak boleh bertambah besar"
    assert any("tanpa penyalinan" in r.message for r in caplog.records), \
        "kegagalan hardlink wajib tercatat di log"

    # Dan streaming langsung dari path asli tetap bekerja setelahnya.
    token = db.create_token("jobexdev", str(out), "download")
    with TestClient(app) as c:
        r = c.get(f"/f/{token}")
        assert r.status_code == 200 and r.content == PAYLOAD
