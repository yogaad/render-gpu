"""Tes PRE-WARM dispatcher (mas, 2026-12-06 11:52 + tambahan 12:01).

Perilaku yang dikunci:
1. POST /prewarm -> pod boot; panggilan kedua saat pod hangat = no-op
   sukses yang menyebut pod yang sama (maks 1 pod pre-warm).
2. Tanpa job dalam jendela idle -> pod diterminasi otomatis, baris ledger
   kind='prewarm' berstatus 'expired' MEMBAWA biaya umur penuh pod
   (mengurangi cap harian lewat spent_today_usd) — pod yatim tak tercatat
   tidak boleh ada.
3. Job asr memakai pod hangat lewat jalur sesi bersama; job render
   MENGADOPSI pod pre-warm — keduanya TANPA boot baru; ledger ditutup
   'done' (consumed, biaya 0 karena umur pod dibebankan ke job).
4. COOLDOWN: pre-warm terbuang -> panggilan berikutnya ditolak 429 dengan
   status 'cooldown' + sisa detik, tanpa boot.
5. CAP HARIAN: boot pre-warm ke-11 dalam sehari (WIB) ditolak 429 dengan
   alasan prewarm_daily_cap, tanpa boot.
6. PENGHITUNG persisten prewarm_stats bertambah benar: booted/used/wasted.
7. x-app wajib saat RG_REQUIRE_X_APP aktif (sama seperti endpoint lain).
"""
import time

import pytest
from fastapi.testclient import TestClient

from dispatcher import config, db, service
from dispatcher.main import app
from dispatcher.pod import MockSession


def _reset_prewarm():
    """Bersihkan keadaan pre-warm antar tes tanpa memicu settle/cooldown."""
    s = service._session
    if s is not None:
        try:
            s.prewarm_ledger_id = None  # bersih-bersih tes: jangan settle
        except Exception:
            pass
        service._session = None
        try:
            s.terminate_and_confirm()
        except Exception:
            pass
        db.set_kv("session_pod", "")
    service._prewarm_req = None
    db.set_kv("prewarm_cooldown_until", "")


@pytest.fixture(autouse=True)
def _clean():
    _reset_prewarm()
    yield
    _reset_prewarm()


def _wait_until(fn, timeout=30, what="kondisi"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = fn()
        if v:
            return v
        time.sleep(0.3)
    raise AssertionError(f"timeout menunggu {what}")


def _wait_warm():
    return _wait_until(lambda: service._session, what="pod prewarm hangat")


def _prewarm_rows_since(t0):
    with db._lock:
        rows = db._db.execute(
            "SELECT * FROM jobs WHERE kind='prewarm' AND created_at>=?",
            (t0,)).fetchall()
    return [dict(r) for r in rows]


def _rated_session(rate=0.36, age_s=300):
    s = MockSession(config.GPU_PRIMARY)
    s.rate = rate
    s.started_at = time.time() - age_s
    return s


def test_prewarm_noop_second_call():
    t0 = time.time()
    with TestClient(app) as c:
        r1 = c.post("/prewarm", headers={"x-app": "ytclip"}, json={})
        assert r1.status_code in (200, 202)
        sess = _wait_warm()
        pod_id = sess.pod_id
        # panggilan kedua: no-op sukses, pod yang sama disebut
        r2 = c.post("/prewarm", headers={"x-app": "ytclip"}, json={})
        assert r2.status_code == 200
        body = r2.json()
        assert body["status"] == "warm" and body["pod_id"] == pod_id
        st = c.get("/prewarm", headers={"x-app": "ytclip"}).json()
        assert st["status"] == "warm" and st["pod_id"] == pod_id
        assert st["today"]["booted"] >= 1
    rows = _prewarm_rows_since(t0)
    assert len(rows) == 1, "maks 1 pod prewarm: hanya 1 baris ledger"


def test_prewarm_requires_x_app_when_enforced(monkeypatch):
    monkeypatch.setattr(config, "REQUIRE_X_APP", True)
    with TestClient(app) as c:
        assert c.post("/prewarm", json={}).status_code == 400
        r = c.post("/prewarm", headers={"x-app": "ytclip"}, json={})
        assert r.status_code in (200, 202)


def test_prewarm_orphan_timeout_costs_and_counts(monkeypatch):
    """Pod pre-warm mati tanpa job: ledger 'expired' membawa biaya umur
    penuh, penghitung wasted +1, cooldown dimulai."""
    stats0 = db.prewarm_stats()
    spent0 = db.spent_today_usd()
    sess = _rated_session(rate=0.36, age_s=300)

    def fake_start(job, dedicated=False, stock_budget_s=None):
        service._session = sess
        return sess

    monkeypatch.setattr(service, "_start_session", fake_start)
    monkeypatch.setattr(config, "PREWARM_COOLDOWN_SECONDS", 300)
    res = service.request_prewarm("ytclip")
    assert res["status"] == "warming"
    lid = service._prewarm_req["ledger_id"]
    _wait_until(lambda: service._session is sess, what="sesi prewarm mulai")
    _wait_until(lambda: getattr(sess, "prewarm_deadline", None), what="deadline prewarm")
    # paksa jendela idle lewat -> run_loop harus menerminasi + settle yatim
    sess.prewarm_deadline = time.time() - 1
    row = _wait_until(lambda: (db.get_job(lid) or {}).get("status") == "expired"
                      and db.get_job(lid), what="ledger expired")
    assert row["cost_usd"] == pytest.approx(300 / 3600.0 * 0.36, rel=0.1)
    assert row["cost_usd"] > 0.02, "biaya pod yatim WAJIB tercatat"
    assert db.spent_today_usd() >= spent0 + row["cost_usd"] - 1e-9, \
        "biaya yatim mengurangi cap harian"
    stats1 = db.prewarm_stats()
    assert stats1["wasted"] == stats0["wasted"] + 1
    assert stats1["used"] == stats0["used"]
    assert service._cooldown_remaining_s() > 0, "cooldown wajib dimulai"


def test_cooldown_rejects_next_prewarm():
    db.set_kv("prewarm_cooldown_until", str(time.time() + 300))
    t0 = time.time()
    with TestClient(app) as c:
        r = c.post("/prewarm", headers={"x-app": "ytclip"}, json={})
        assert r.status_code == 429
        body = r.json()
        assert body["status"] == "cooldown"
        assert 0 < body["cooldown_remaining_s"] <= 300
    assert service._prewarm_req is None, "cooldown: tidak boleh ada permintaan boot"
    assert service._session is None
    assert _prewarm_rows_since(t0) == [], "cooldown: tidak boleh ada ledger/boot baru"


def test_daily_cap_rejects_eleventh(monkeypatch):
    day = db.wib_day()
    before = db.prewarm_stats()
    with db._lock:
        db._db.execute("INSERT INTO prewarm_stats (day, booted, used, wasted) "
                       "VALUES (?,0,0,0) ON CONFLICT(day) DO NOTHING", (day,))
        db._db.execute("UPDATE prewarm_stats SET booted=? WHERE day=?",
                       (config.PREWARM_DAILY_MAX, day))
        db._db.commit()
    try:
        t0 = time.time()
        with TestClient(app) as c:
            r = c.post("/prewarm", headers={"x-app": "ytclip"}, json={})
            assert r.status_code == 429
            body = r.json()
            assert body["status"] == "refused"
            assert body["reason"] == "prewarm_daily_cap"
        assert service._prewarm_req is None
        assert _prewarm_rows_since(t0) == [], "cap: panggilan ke-11+ tanpa boot/ledger"
    finally:
        with db._lock:
            db._db.execute("UPDATE prewarm_stats SET booted=? WHERE day=?",
                           (before["booted"], day))
            db._db.commit()


def test_asr_job_uses_warm_pod(monkeypatch, tmp_path):
    """Job asr memakai pod pre-warm: pod_id sama, _start_session hanya
    dipanggil SEKALI (boot pre-warm), ledger consumed + penghitung used."""
    stats0 = db.prewarm_stats()
    boots = []
    orig_start = service._start_session

    def counting_start(job, dedicated=False, stock_budget_s=None):
        boots.append(job["kind"])
        return orig_start(job, dedicated=dedicated)

    monkeypatch.setattr(service, "_start_session", counting_start)
    res = service.request_prewarm("ytclip")
    assert res["status"] == "warming"
    lid = service._prewarm_req["ledger_id"]
    sess = _wait_warm()
    material = tmp_path / "chunk.flac"
    material.write_bytes(b"fLaC-warm")
    jid = db.new_job("ytclip", "asr", {"language": "id"}, str(material))
    job = _wait_until(lambda: (db.get_job(jid) or {}).get("status") == "done"
                      and db.get_job(jid), what="job asr selesai")
    assert job["pod_id"] == sess.pod_id, "job wajib jalan di pod hangat"
    assert boots == ["render"], "hanya boot pre-warm (pseudo render); TANPA boot baru"
    row = _wait_until(lambda: (db.get_job(lid) or {}).get("status") == "done"
                      and db.get_job(lid), what="ledger consumed")
    assert row["cost_usd"] == 0.0, "umur pod dibebankan ke job, bukan ledger"
    assert db.prewarm_stats()["used"] == stats0["used"] + 1


def test_render_job_adopts_warm_pod(monkeypatch, tmp_path):
    """Job render MENGADOPSI pod pre-warm sebagai pod khususnya: pod_id
    sama, tanpa boot khusus baru, ledger consumed."""
    boots = []
    orig_start = service._start_session

    def counting_start(job, dedicated=False, stock_budget_s=None):
        boots.append((job["kind"], dedicated))
        return orig_start(job, dedicated=dedicated)

    monkeypatch.setattr(service, "_start_session", counting_start)
    res = service.request_prewarm("ytclip")
    assert res["status"] == "warming"
    lid = service._prewarm_req["ledger_id"]
    sess = _wait_warm()
    material = tmp_path / "segmen.mp4"
    material.write_bytes(b"video-warm")
    jid = db.new_job("ytclip", "render", {}, str(material))
    job = _wait_until(lambda: (db.get_job(jid) or {}).get("status") == "done"
                      and db.get_job(jid), what="job render selesai")
    assert job["pod_id"] == sess.pod_id, "render wajib memakai pod pre-warm"
    assert boots == [("render", False)], \
        "satu-satunya boot adalah pre-warm; render TIDAK boot pod khusus baru"
    row = db.get_job(lid)
    assert row["status"] == "done" and row["cost_usd"] == 0.0
