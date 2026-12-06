"""Tes akuntansi biaya UMUR PENUH pod + identitas x-app (mas, 2026-12-06 10:32).

Latar (trace biaya 2026-12-06 10:20): cost_usd lama hanya menghitung
pod_seconds (jendela eksekusi run_job) sehingga biaya nyata terkurang catat
(boot pod 1-4 menit tak terhitung), dan endpoint sinkron melabeli semua
pemanggil tanpa header x-app sebagai "ytclip" (job orbquoted tercatat
sebagai ytclip). Tes ini mengunci perilaku baru:

1. Job pod khusus (render): cost = tarif x UMUR PENUH pod (create ->
   terminate terkonfirmasi), walau jendela eksekusinya kecil.
2. Selisih saldo API sebelum/sesudah pod tercatat sebagai balance_delta_usd.
3. Rekonsiliasi sesi bersama: ekor umur pod dibebankan ke job terakhir dan
   selisih saldo sesi dibagikan pro-rata.
4. Budget jalan job menyusut oleh umur pod yang sudah terbakar.
5. x-app: tanpa header -> "unknown" (BUKAN "ytclip"); header tercatat apa
   adanya; penegakan 400 hanya saat RG_REQUIRE_X_APP aktif.
"""
import io
import time

import pytest
from fastapi.testclient import TestClient

from dispatcher import config, db, service
from mediautil import audio_bytes
from dispatcher.main import app
from dispatcher.pod import MockSession


def _fake_dedicated_session(rate=0.36, age_s=600):
    s = MockSession("NVIDIA RTX A5000")
    s.rate = rate
    s.started_at = time.time() - age_s
    return s


def test_dedicated_job_cost_uses_full_pod_lifetime(tmp_path, monkeypatch):
    """Pod berumur 600 dtk tapi eksekusi job ~0 dtk: biaya tercatat harus
    berbasis 600 dtk (umur penuh), BUKAN jendela eksekusi."""
    material = tmp_path / "segmen.mp4"
    material.write_bytes(b"video-mock")
    sess = _fake_dedicated_session(rate=0.36, age_s=600)
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "_start_session",
                        lambda job, dedicated=False, **kw: sess)
    jid = db.new_job("ytclip", "render", {}, str(material))
    service._process(db.get_job(jid))
    job = db.get_job(jid)
    assert job["status"] == "done"
    assert job["pod_seconds"] < 60, "jendela eksekusi memang kecil di tes ini"
    assert job["pod_lifetime_s"] >= 600, "umur penuh pod wajib tercatat"
    expected = job["pod_lifetime_s"] / 3600.0 * 0.36
    assert job["cost_usd"] == pytest.approx(expected, rel=0.02)
    assert job["cost_usd"] > 0.05, "biaya umur penuh >> biaya jendela eksekusi (~0)"
    assert job["cost_source"] == "rate_x_lifetime_est"
    # Backend mock: saldo konstan -> selisih terukur 0.0 dan TERCATAT (bukan NULL)
    assert job["balance_delta_usd"] == 0.0
    # Pagar harian membaca kolom yang sama -> biaya umur penuh ikut terhitung
    assert db.spent_today_usd() >= job["cost_usd"]


def test_balance_delta_measured_for_dedicated_job(tmp_path, monkeypatch):
    """Saldo API turun $0,06 selama pod hidup -> balance_delta_usd job = 0,06,
    terpisah dari estimasi tarif."""
    material = tmp_path / "segmen2.mp4"
    material.write_bytes(b"video-mock")

    class FakeClient:
        def __init__(self):
            self._vals = [10.0, 9.94]  # sebelum pod dibuat -> sesudah terminate

        def balance(self):
            return self._vals.pop(0) if self._vals else 9.94

    monkeypatch.setattr(service, "_client", FakeClient())
    sess = _fake_dedicated_session(rate=0.36, age_s=600)
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "_start_session",
                        lambda job, dedicated=False, **kw: sess)
    jid = db.new_job("ytclip", "render", {}, str(material))
    service._process(db.get_job(jid))
    job = db.get_job(jid)
    assert job["status"] == "done"
    assert job["balance_delta_usd"] == pytest.approx(0.06, abs=1e-6)


def test_run_budget_shrinks_with_pod_age(monkeypatch):
    monkeypatch.setattr(config, "MAX_JOB_USD", 0.30)
    monkeypatch.setattr(config, "POD_MAX_SECONDS", 900)
    s = MockSession("NVIDIA RTX A5000")
    s.rate = 0.16
    # Pod segar: yang mengikat pagu umur 900 dtk (pagu biaya 6.750 dtk)
    assert service._job_run_budget_s(s, 0.0) == pytest.approx(900.0)
    # Pod sudah terbakar 600 dtk (boot/probe/jeda): sisa 300 dtk
    assert service._job_run_budget_s(s, 600.0) == pytest.approx(300.0)
    # Pagu biaya job yang kecil tetap menang pada pod segar
    monkeypatch.setattr(config, "MAX_JOB_USD", 0.01)
    assert service._job_run_budget_s(s, 0.0) == pytest.approx(225.0)


def test_reconcile_distributes_tail_and_balance_delta(monkeypatch):
    jid_a = db.new_job("ytclip", "asr", {}, None)
    db.update_job(jid_a, status="done", cost_usd=0.03, pod_seconds=100,
                  finished_at=time.time())
    jid_b = db.new_job("orbquoted", "asr", {}, None)
    db.update_job(jid_b, status="done", cost_usd=0.01, pod_seconds=50,
                  finished_at=time.time())

    class FakeClient:
        def balance(self):
            return 9.90

    monkeypatch.setattr(service, "_client", FakeClient())
    s = MockSession("NVIDIA RTX A5000")
    s.rate = 0.36
    s.started_at = time.time() - 900
    s.terminated_at = time.time()          # umur penuh sesi ~= 900 dtk
    s.billed_through_s = 800.0             # 800 dtk sudah dibebankan
    s.served = [jid_a, jid_b]
    s.balance_before = 10.0                # selisih sesi terukur = $0,10
    service._reconcile_session(s)

    a, b = db.get_job(jid_a), db.get_job(jid_b)
    # Ekor 100 dtk x $0,36/jam = $0,01 -> dibebankan ke job terakhir (B)
    assert b["cost_usd"] == pytest.approx(0.02, abs=0.002)
    assert b["pod_lifetime_s"] >= 900
    # Selisih saldo $0,10 dibagi pro-rata biaya final (A 0,03 : B 0,02)
    assert a["balance_delta_usd"] == pytest.approx(0.06, abs=0.002)
    assert b["balance_delta_usd"] == pytest.approx(0.04, abs=0.002)


# ---------------- identitas x-app ----------------

def _latest_job_app():
    with db._lock:
        row = db._db.execute(
            "SELECT app FROM jobs ORDER BY rowid DESC LIMIT 1").fetchone()
    return row[0]


def _post_transcription(client, payload, headers=None):
    files = {"file": ("chunk.flac", io.BytesIO(payload), "audio/flac")}
    data = {"model": "whisper-large-v3-turbo", "response_format": "verbose_json",
            "timestamp_granularities[]": ["word", "segment"], "language": "id"}
    return client.post("/v1/audio/transcriptions", files=files, data=data,
                       headers=headers or {})


def test_x_app_missing_recorded_unknown_not_ytclip():
    with TestClient(app) as c:
        r = _post_transcription(c, audio_bytes(11))
        assert r.status_code == 200
    assert _latest_job_app() == "unknown"


def test_x_app_header_recorded():
    with TestClient(app) as c:
        r = _post_transcription(c, audio_bytes(12),
                                headers={"x-app": "orbquoted"})
        assert r.status_code == 200
    assert _latest_job_app() == "orbquoted"


def test_x_app_enforced_only_when_switch_on(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "REQUIRE_X_APP", True)
    material = tmp_path / "bahan.flac"
    material.write_bytes(audio_bytes(15))
    with TestClient(app) as c:
        # Endpoint sinkron tanpa x-app -> 400
        r = _post_transcription(c, audio_bytes(13))
        assert r.status_code == 400
        # POST /jobs tanpa app (body maupun header) -> 400
        r = c.post("/jobs", json={"kind": "asr",
                                  "material_path": str(material)})
        assert r.status_code == 400
        # Dengan identitas di body -> diterima
        r = c.post("/jobs", json={"app": "stickclip", "kind": "asr",
                                  "material_path": str(material)})
        assert r.status_code == 201
        # Dengan header x-app -> diterima dan tercatat
        r = _post_transcription(c, audio_bytes(14),
                                headers={"x-app": "orbquoted"})
        assert r.status_code == 200
    assert _latest_job_app() == "orbquoted"
