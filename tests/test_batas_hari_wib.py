"""Tes sinkron batas hari dispatcher (keputusan mas 2026-12-07 10:28).

Latar: spent_today_usd() lama memakai lantai hari UTC (reset 07:00 WIB),
sementara penghitung pre-warm memakai hari WIB (wib_day). Akibatnya cap
biaya $0,50/hari bisa tembus 2x dalam satu hari WIB, dan /health
spent_today_usd menunjukkan 0.0 pukul 00:00-07:00 WIB padahal hari WIB
sudah membelanjakan biaya (terkonfirmasi Clockwerk 2026-12-07 08:22 dari
db.py live dc68a01; temuan awal Rubick).

Perilaku baru yang dikunci tes ini: spent_today_usd() menghitung job yang
finished_at >= tengah malam WIB hari ini — hari yang sama persis dengan
prewarm_stats()/wib_day().

DB tes dipakai bersama satu sesi pytest (conftest): tes memakai pola
DELTA (catat spent sebelum, assert selisih) DAN menghapus job sisipannya
sesudah tiap tes — tanpa pembersihan, biaya sisipan (total > cap harian)
membuat tes cap/prewarm di file lain ditolak 429.
"""
import calendar
import time

import pytest

from dispatcher import db


def _wib_midnight_epoch():
    """Epoch tengah malam WIB hari ini (00:00 WIB = 17:00 UTC kemarin)."""
    return calendar.timegm(time.strptime(db.wib_day(), "%Y-%m-%d")) - 7 * 3600


@pytest.fixture
def job_sisipan():
    """Sisipkan job selesai; SEMUA sisipan dihapus sesudah tes."""
    jids = []

    def buat(cost, finished_at):
        jid = db.new_job("ytclip", "render", {})
        with db._lock:
            db._db.execute(
                "UPDATE jobs SET status='done', finished_at=?, cost_usd=? WHERE id=?",
                (finished_at, cost, jid),
            )
            db._db.commit()
        jids.append(jid)
        return jid

    yield buat
    with db._lock:
        for jid in jids:
            db._db.execute("DELETE FROM jobs WHERE id=?", (jid,))
        db._db.commit()


def test_job_dini_hari_wib_terhitung(job_sisipan):
    """Job 01:00 WIB (sebelum batas UTC lama 07:00 WIB) WAJIB terhitung;
    job 23:00 WIB kemarin TIDAK. Di kode lama delta = 0,05; baru = 0,15."""
    s = _wib_midnight_epoch()
    before = db.spent_today_usd()
    job_sisipan(0.10, s + 3600)        # 01:00 WIB hari ini
    job_sisipan(0.20, s - 3600)        # 23:00 WIB kemarin
    job_sisipan(0.05, s + 8 * 3600)    # 08:00 WIB hari ini (dua-duanya menghitung)
    after = db.spent_today_usd()
    assert after - before == pytest.approx(0.15)


def test_tengah_malam_wib_memisahkan_hari(job_sisipan):
    """Job tepat di tengah malam WIB masuk hari baru; 1 detik sebelumnya tidak."""
    s = _wib_midnight_epoch()
    before = db.spent_today_usd()
    job_sisipan(1.00, s - 1)   # 23:59:59 WIB kemarin -> di luar
    job_sisipan(2.00, s)       # 00:00:00 WIB hari ini -> di dalam
    after = db.spent_today_usd()
    assert after - before == pytest.approx(2.00)


def test_konsisten_dengan_hari_prewarm(job_sisipan):
    """Hari yang dipakai spent_today_usd == hari prewarm_stats (wib_day):
    job 00:01 WIB hari ini terhitung, dan day prewarm == wib_day()."""
    s = _wib_midnight_epoch()
    before = db.spent_today_usd()
    job_sisipan(0.07, s + 60)
    after = db.spent_today_usd()
    assert after - before == pytest.approx(0.07)
    assert db.prewarm_stats()["day"] == db.wib_day()
