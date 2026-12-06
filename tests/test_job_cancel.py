"""Tes endpoint batal job dispatcher (mas 2026-12-06 19:23).

Latar: user membatalkan render di ytclip -> job GPU di dispatcher TIDAK
boleh jadi yatim (pod terus berbayar). Kontrak POST /jobs/{id}/cancel:
- queued    -> langsung 'cancelled', pod tidak pernah dinyalakan, biaya 0.
- running   -> pod sesi aktif diterminasi saat itu juga; _process menutup
               job sebagai 'cancelled' dengan biaya umur pod TERCATAT.
- preparing -> ditandai; run_loop menutup sebelum eksekusi.
- terminal  -> idempoten, status tidak berubah.
- bukan pemilik (x-app lain) -> 403; id tak dikenal -> 404.

Semua tanpa pod sungguhan (sesi palsu), tanpa biaya.
"""
import threading
import time

from fastapi.testclient import TestClient

from dispatcher import db, service
from dispatcher.main import app


def _mkjob(app_name="ytclip", kind="render", status="queued"):
    jid = db.new_job(app_name, kind, {}, None)
    if status != "queued":
        db.update_job(jid, status=status)
    return db.get_job(jid)


def test_cancel_queued_langsung_cancelled():
    job = _mkjob()
    res = service.request_cancel(job)
    assert res["action"] == "cancelled"
    after = db.get_job(job["id"])
    assert after["status"] == "cancelled"
    assert after["cost_usd"] in (None, 0, 0.0)
    # job batal TIDAK pernah diambil run_loop
    assert db.next_queued_job() is None


def test_cancel_terminal_idempoten():
    job = _mkjob()
    db.update_job(job["id"], status="done", finished_at=time.time())
    res = service.request_cancel(db.get_job(job["id"]))
    assert res["action"] == "already_terminal"
    assert db.get_job(job["id"])["status"] == "done"


def test_cancel_tak_dikenal_none():
    assert db.get_job("tidakada123") is None


class _SlowSession:
    """Sesi palsu render: run_job menggantung sampai pod diterminasi,
    lalu SSH putus (pengecualian) — meniru pod sungguhan yang dibunuh."""

    def __init__(self):
        self.pod_id = "fakepod-cancel"
        self.gpu = "NVIDIA RTX A5000"
        self.rate = 0.16
        self.started_at = time.time()
        self.billed_through_s = 0.0
        self.balance_before = None
        self.served = []
        self.last_transfer = {"mode": "fake"}
        self.terminated_at = None
        self.terminated_confirmed = False
        self._dead = threading.Event()

    @property
    def elapsed_s(self):
        return time.time() - self.started_at

    def run_job(self, job, budget_s):
        if not self._dead.wait(timeout=20):
            raise AssertionError("pod tidak pernah diterminasi")
        raise RuntimeError("ssh: koneksi putus (pod diterminasi)")

    def terminate(self):
        self._dead.set()
        self.terminated_at = time.time()

    def terminate_and_confirm(self, timeout=30):
        self.terminate()
        self.terminated_confirmed = True
        return self.terminated_at

    def lifetime_s(self):
        return (self.terminated_at or time.time()) - self.started_at


def test_cancel_running_render_pod_mati_job_cancelled_biaya_tercatat(monkeypatch):
    fake = _SlowSession()
    monkeypatch.setattr(service, "_start_session", lambda *a, **k: fake)
    monkeypatch.setattr(service, "client", lambda: type("C", (), {"balance": staticmethod(lambda: 9.0)})())
    job = _mkjob(kind="render")
    t = threading.Thread(target=service._process, args=(job,), daemon=True)
    t.start()
    # tunggu job benar-benar running di sesi
    for _ in range(100):
        cur = db.get_job(job["id"])
        if cur["status"] == "running" and service._current_job_id == job["id"]:
            break
        time.sleep(0.05)
    assert db.get_job(job["id"])["status"] == "running"
    res = service.request_cancel(db.get_job(job["id"]))
    assert res["action"] == "cancelling"
    t.join(timeout=20)
    assert not t.is_alive()
    after = db.get_job(job["id"])
    assert after["status"] == "cancelled"
    assert fake.terminated_at is not None
    # akuntansi umur pod tetap jalan untuk job batal (bukan 0 paksa)
    assert after["pod_lifetime_s"] is not None and after["pod_lifetime_s"] >= 0
    assert after["cost_usd"] is not None and after["cost_usd"] >= 0


def test_endpoint_404_dan_403_dan_200(monkeypatch):
    # Matikan run_loop bawaan startup TestClient: tanpa ini antrean mock
    # akan diproses loop sungguhan menjadi 'done' sebelum sempat dibatalkan.
    monkeypatch.setattr(service, "run_loop", lambda: None)
    job = _mkjob(app_name="ytclip")
    with TestClient(app) as c:
        r = c.post("/jobs/tidakada123/cancel", headers={"x-app": "ytclip"})
        assert r.status_code == 404
        r = c.post(f"/jobs/{job['id']}/cancel", headers={"x-app": "orbquoted"})
        assert r.status_code == 403
        r = c.post(f"/jobs/{job['id']}/cancel", headers={"x-app": "ytclip"})
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "cancelled"
        assert body["cancel_action"] == "cancelled"
        # idempoten: panggil lagi -> tetap 200, status sama
        r = c.post(f"/jobs/{job['id']}/cancel", headers={"x-app": "ytclip"})
        assert r.status_code == 200
        assert r.json()["cancel_action"] == "already_terminal"
