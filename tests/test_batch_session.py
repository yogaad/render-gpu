"""Batch render 1 sesi pod (Rubick, Exort 2026-12-06 22:52).

Kriteria LULUS (skrip Rubick ~/exort/uji-batch-sesi.py): batch >=3 klip
render -> tepat 1 baris session di ledger, jobs = semua klip batch,
1 pod_id/gpu, batch_id sama. Tes di sini memakai executor mock (tanpa pod,
tanpa biaya): perilaku sesi + grace + baris ledger dibuktikan di level unit.
"""
import json
import time

import pytest
from fastapi.testclient import TestClient

from dispatcher import config, db, service
from dispatcher.main import app


@pytest.fixture(autouse=True)
def _reset_session(monkeypatch):
    monkeypatch.setattr(service, "client",
                        lambda: type("C", (), {"balance": staticmethod(lambda: 9.0)})())
    old = service._session
    service._session = None
    yield
    service._session = old


def _mkjob(kind="render", batch_id=None, app="ytclip"):
    jid = db.new_job(app, kind, {"clips": [{"start": 0, "end": 5}]},
                     batch_id=batch_id)
    return db.get_job(jid)


def test_batch_id_disimpan_dari_header_dan_params():
    with TestClient(app) as c:
        r = c.post("/jobs", headers={"x-batch-id": "batch-hdr-1"},
                   json={"app": "ytclip", "kind": "render",
                         "params": {"source_url": "https://contoh/x.mp4"}})
        assert r.status_code == 201
        job = c.get(f"/jobs/{r.json()['id']}").json()
        assert job["batch_id"] == "batch-hdr-1"
        # params.batch_id saja (tanpa header) juga tersimpan
        r = c.post("/jobs", json={"app": "ytclip", "kind": "render",
                                  "params": {"source_url": "https://contoh/x.mp4",
                                             "batch_id": "batch-prm-2"}})
        assert r.status_code == 201
        assert c.get(f"/jobs/{r.json()['id']}").json()["batch_id"] == "batch-prm-2"
        # header menang atas params bila keduanya ada
        r = c.post("/jobs", headers={"x-batch-id": "batch-hdr-3"},
                   json={"app": "ytclip", "kind": "render",
                         "params": {"source_url": "https://contoh/x.mp4",
                                    "batch_id": "batch-prm-3"}})
        assert c.get(f"/jobs/{r.json()['id']}").json()["batch_id"] == "batch-hdr-3"
        # batch_id tak valid ditolak
        r = c.post("/jobs", headers={"x-batch-id": "x" * 65},
                   json={"app": "ytclip", "kind": "render",
                         "params": {"source_url": "https://contoh/x.mp4"}})
        assert r.status_code == 400


def test_render_batch_pakai_satu_sesi_bersama(tmp_path):
    bid = "batch-sesi-1"
    log = tmp_path / "render-log.jsonl"
    config.COST_LOG = str(log)
    ids = []
    for _ in range(3):
        job = _mkjob(batch_id=bid)
        service._process(db.get_job(job["id"]))
        ids.append(job["id"])
    assert service._session is not None, "sesi bersama harus hidup sesudah batch"
    pod = service._session.pod_id
    for jid in ids:
        j = db.get_job(jid)
        assert j["status"] == "done"
        assert j["pod_id"] == pod, "semua klip batch harus 1 pod"
        assert j["batch_id"] == bid
    assert list(service._session.served) == ids
    service._stop_session()
    rows = [json.loads(x) for x in log.read_text().splitlines()]
    sesi = [r for r in rows if r.get("type") == "session"]
    assert len(sesi) == 1, f"tepat 1 baris session, dapat {len(sesi)}"
    assert sesi[0]["batch_id"] == bid
    assert sesi[0]["jobs"] == ids
    assert sesi[0]["pod_id"] if "pod_id" in sesi[0] else sesi[0]["job_id"] == pod


def test_grace_menahan_sesi_batch():
    bid = "batch-grace-1"
    job = _mkjob(batch_id=bid)
    service._process(db.get_job(job["id"]))
    s = service._session
    assert s is not None
    assert service._batch_grace_active(s) is True  # baru selesai < 25 dtk
    # job batch lain masih antre -> grace aktif
    j2 = _mkjob(batch_id=bid)
    assert db.batch_has_active(bid, "ytclip") is True
    assert service._batch_grace_active(s) is True
    service._process(db.get_job(j2["id"]))
    # grace habis (simulasi 30 dtk lalu) + tidak ada job aktif -> boleh stop
    s.batch_last_done_at = time.time() - 30
    assert service._batch_grace_active(s) is False
    service._stop_session()


def test_render_batch_ganti_sesi_tanpa_nvenc(monkeypatch):
    from dispatcher.pod import MockSession
    lama = MockSession("A4500")
    lama.nvenc = None  # sesi ASR: belum pernah probe NVENC
    lama.pod_id = "pod-asr-lama"
    service._session = lama
    job = _mkjob(batch_id="batch-nvenc-1")
    service._process(db.get_job(job["id"]))
    assert service._session is not lama
    assert db.get_job(job["id"])["status"] == "done"
    service._stop_session()


def test_render_tanpa_batch_tetap_dedicated():
    job = _mkjob(batch_id=None)
    service._process(db.get_job(job["id"]))
    assert db.get_job(job["id"])["status"] == "done"
    # pod khusus tidak disimpan sebagai sesi bersama
    assert service._session is None
