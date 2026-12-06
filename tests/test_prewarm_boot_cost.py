"""Tes biaya pod gagal-boot di jalur pre-warm (tugas Clockwerk malam 2026-12-06).

Celah: _start_prewarm_session membuang biaya pod yang sempat hidup lalu
gagal boot — _start_session menempelkan pod_cost_usd/pod_lifetime_s pada
pengecualian (pola _fallback_pod_start di jalur job), tapi handler prewarm
hanya mencatat stock_wait_s. Tanpa perbaikan, biaya itu hilang dari ledger
(pelajaran koreksi manual $0,0253 di jalur ASR, job 9f959cf7fcc1/d05d9683b6d5).

Pengecualian: batal-stok (pod tidak pernah ada) TETAP $0 — bukan biaya.
Semua tanpa pod sungguhan, tanpa biaya.
"""
import time

from dispatcher import config, db, service


def _req(monkeypatch, raise_fn):
    """Pasang permintaan pre-warm palsu + _start_session yang gagal."""
    monkeypatch.setattr(service, "_start_session", raise_fn)
    monkeypatch.setattr(service, "client", lambda: type("C", (), {"balance": staticmethod(lambda: 9.0)})())
    lid = db.new_job("ytclip", "prewarm",
                     {"prewarm": True, "idle_seconds": config.PREWARM_IDLE_SECONDS},
                     status="prewarm")
    service._prewarm_req = {"app": "ytclip", "ledger_id": lid, "requested_at": time.time()}
    return lid


def test_gagal_boot_biaya_tercatat(monkeypatch):
    def _boom(*a, **k):
        e = service.PodError("pod tidak siap SSH dalam batas waktu")
        e.pod_cost_usd = 0.0127
        e.pod_lifetime_s = 240
        e.stock_wait_s = 55.0
        raise e
    lid = _req(monkeypatch, _boom)
    service._start_prewarm_session()
    row = db.get_job(lid)
    assert row["status"] == "failed"
    assert row["cost_usd"] == 0.0127
    assert row["pod_lifetime_s"] == 240
    assert row["cost_source"] == "rate_x_lifetime_est"
    assert row["stock_wait_s"] == 55.0
    assert "boot prewarm gagal" in (row["error"] or "")
    assert service._prewarm_req is None


def test_batal_stok_tetap_nol(monkeypatch):
    def _boom(*a, **k):
        e = service.PodError("GPU_STOCK_EXHAUSTED: tidak ada stok")
        e.stock_wait_s = 300.0
        raise e
    lid = _req(monkeypatch, _boom)
    service._start_prewarm_session()
    row = db.get_job(lid)
    assert row["status"] == "failed"
    assert row["cost_usd"] in (None, 0, 0.0)
    assert "stok-batal" in (row["error"] or "")
