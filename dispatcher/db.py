"""Antrean SQLite + token file sementara + log biaya JSONL."""
import calendar
import json
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import config

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  app TEXT NOT NULL,
  kind TEXT NOT NULL,               -- asr | render | prewarm (baris ledger, bukan job antrean)
  status TEXT NOT NULL,             -- queued|preparing|running|done|failed|fallback|cancelled
  params_json TEXT NOT NULL DEFAULT '{}',
  material_path TEXT,
  result_json TEXT,
  error TEXT,
  pod_id TEXT,
  gpu TEXT,
  dedupe_key TEXT,
  cost_usd REAL DEFAULT 0,
  pod_seconds INTEGER DEFAULT 0,
  pod_lifetime_s INTEGER DEFAULT 0,
  balance_delta_usd REAL,
  cost_source TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  finished_at REAL
);
CREATE TABLE IF NOT EXISTS tokens (
  token TEXT PRIMARY KEY,
  job_id TEXT NOT NULL,
  path TEXT NOT NULL,
  purpose TEXT NOT NULL,            -- download | upload
  expires_at REAL NOT NULL,
  consumed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS prewarm_stats (
  day TEXT PRIMARY KEY,             -- tanggal WIB 'YYYY-MM-DD'
  booted INTEGER DEFAULT 0,         -- pod prewarm yang benar-benar boot hari itu
  used INTEGER DEFAULT 0,           -- berakhir TERPAKAI (job datang saat pod hangat)
  wasted INTEGER DEFAULT 0          -- berakhir TERBUANG (mati tanpa job -> cooldown)
);
"""


def _conn():
    c = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WALLET".replace("WALLET", "WAL"))
    return c


_db = _conn()
with _lock:
    _db.executescript(SCHEMA)
    _db.commit()
    # Migrasi DB lama (keputusan mas 2026-12-06 10:32): kolom akuntansi umur
    # penuh pod. cost_usd kini = estimasi tarif x UMUR PENUH pod (angka
    # penegakan cap); balance_delta_usd = selisih saldo API terukur (boleh
    # NULL bila belum terposting); cost_source menandai asal angka.
    _existing = {r[1] for r in _db.execute("PRAGMA table_info(jobs)")}
    for _col, _ddl in (("pod_lifetime_s", "INTEGER DEFAULT 0"),
                       ("balance_delta_usd", "REAL"),
                       ("cost_source", "TEXT"),
                       # Waktu tunggu stok per job (mas 2026-12-06 12:51):
                       # detik dari upaya create pod pertama s/d pod didapat
                       # (atau s/d keputusan fallback stok). Baris prewarm
                       # ikut mencatat (batal-stok = +-budget prewarm 300).
                       ("stock_wait_s", "REAL DEFAULT 0"),
                       # Batch render 1 sesi pod (Rubick): id batch
                       # dari header x-batch-id / params.batch_id.
                       ("batch_id", "TEXT"),
                       # Endpoint batal job (mas 2026-12-06 19:23): 1 = batal
                       # diminta (preparing/running).
                       ("cancel_requested", "INTEGER DEFAULT 0"),
                       # Cloud asal pod pemenang (mas 15:05): laporan
                       # biaya membedakan Community vs Secure.
                       ("cloud", "TEXT")):
        if _col not in _existing:
            _db.execute(f"ALTER TABLE jobs ADD COLUMN {_col} {_ddl}")
    _db.commit()


def new_job(app, kind, params, material_path=None, dedupe_key=None, status="queued", batch_id=None):
    jid = uuid.uuid4().hex[:12]
    now = time.time()
    with _lock:
        _db.execute(
            "INSERT INTO jobs (id, app, kind, status, params_json, material_path, dedupe_key, created_at, updated_at, batch_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (jid, app, kind, status, json.dumps(params or {}), material_path, dedupe_key, now, now, batch_id),
        )
        _db.commit()
    return jid


def find_by_dedupe(dedupe_key):
    """Job terbaru dengan dedupe_key sama yang masih dalam jendela TTL dan tidak gagal total."""
    if not dedupe_key:
        return None
    cutoff = time.time() - config.DEDUPE_TTL_SECONDS
    with _lock:
        row = _db.execute(
            "SELECT * FROM jobs WHERE dedupe_key=? AND created_at>=? AND status!='failed'"
            " ORDER BY created_at DESC LIMIT 1",
            (dedupe_key, cutoff),
        ).fetchone()
    return dict(row) if row else None


def get_job(jid):
    with _lock:
        row = _db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    return dict(row) if row else None


def update_job(jid, **fields):
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k}=?" for k in fields)
    with _lock:
        _db.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), jid))
        _db.commit()


def next_queued_job():
    with _lock:
        row = _db.execute(
            "SELECT * FROM jobs WHERE status IN ('queued','preparing') ORDER BY created_at LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


def queued_jobs():
    with _lock:
        rows = _db.execute(
            "SELECT * FROM jobs WHERE status IN ('queued','preparing') ORDER BY created_at"
        ).fetchall()
    return [dict(r) for r in rows]


def active_jobs():
    with _lock:
        rows = _db.execute(
            "SELECT * FROM jobs WHERE status IN ('queued','preparing','running')"
        ).fetchall()
    return [dict(r) for r in rows]


def batch_has_active(batch_id, app=None):
    """True bila masih ada job queued/preparing/running untuk batch ini
    (dipakai grace sesi batch: pod jangan diterminasi selagi batch jalan)."""
    if not batch_id:
        return False
    with _lock:
        row = _db.execute(
            "SELECT COUNT(*) FROM jobs WHERE batch_id=? AND status IN ('queued','preparing','running')"
            + (" AND app=?" if app else ""),
            (batch_id,) + ((app,) if app else ()),
        ).fetchone()
    return bool(row and row[0])


def requeue_stale():
    """Saat service start: job yang tertinggal di status aktif dikembalikan ke antrean."""
    with _lock:
        _db.execute("UPDATE jobs SET status='queued', updated_at=? WHERE status IN ('preparing','running')",
                    (time.time(),))
        _db.commit()


def expire_stale_prewarm():
    """Saat service start: baris ledger prewarm (kind='prewarm') yang masih
    berstatus 'prewarm' dari proses sebelumnya ditutup 'expired' — pod-nya
    sendiri ditangani jalur session_pod basi / reaper."""
    with _lock:
        _db.execute("UPDATE jobs SET status='expired', finished_at=?, "
                    "error='dispatcher restart saat prewarm menggantung', updated_at=? "
                    "WHERE kind='prewarm' AND status='prewarm'",
                    (time.time(), time.time()))
        _db.commit()


# ---------------- penghitung pre-warm harian (mas 2026-12-06 12:01) ----------------

def wib_day(ts=None):
    """Tanggal kalender WIB (UTC+7) 'YYYY-MM-DD' — acuan cap & penghitung
    harian pre-warm. WIB tidak punya DST, jadi geser +7 jam cukup."""
    return time.strftime("%Y-%m-%d", time.gmtime((ts or time.time()) + 7 * 3600))


def prewarm_stats(day=None):
    """Penghitung pre-warm satu hari WIB: {day, booted, used, wasted}.
    Baca untuk laporan: SELECT * FROM prewarm_stats ORDER BY day DESC."""
    day = day or wib_day()
    with _lock:
        row = _db.execute("SELECT * FROM prewarm_stats WHERE day=?", (day,)).fetchone()
    if row is None:
        return {"day": day, "booted": 0, "used": 0, "wasted": 0}
    return dict(row)


def _prewarm_stat_inc(column):
    day = wib_day()
    with _lock:
        _db.execute("INSERT INTO prewarm_stats (day, booted, used, wasted) "
                    "VALUES (?,0,0,0) ON CONFLICT(day) DO NOTHING", (day,))
        _db.execute(f"UPDATE prewarm_stats SET {column}={column}+1 WHERE day=?", (day,))
        _db.commit()


def prewarm_stat_boot():
    _prewarm_stat_inc("booted")


def prewarm_stat_used():
    _prewarm_stat_inc("used")


def prewarm_stat_wasted():
    _prewarm_stat_inc("wasted")


def spent_today_usd():
    # Batas hari WIB — sama dengan penghitung pre-warm (wib_day), supaya cap
    # biaya harian dan cap pre-warm berbagi satu hari kalender. Tengah malam
    # WIB = 17:00 UTC hari sebelumnya. Dulu lantai hari UTC (reset 07:00 WIB):
    # cap $/hari bisa tembus 2x dalam satu hari WIB dan /health menyesatkan
    # pukul 00:00-07:00 WIB (keputusan mas 2026-12-07 10:28).
    start = calendar.timegm(time.strptime(wib_day(), "%Y-%m-%d")) - 7 * 3600
    with _lock:
        row = _db.execute(
            "SELECT COALESCE(SUM(cost_usd),0) s FROM jobs WHERE finished_at IS NOT NULL AND finished_at>=?",
            (start,),
        ).fetchone()
    return float(row["s"])


def set_kv(key, value):
    with _lock:
        _db.execute("INSERT INTO kv (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value))
        _db.commit()


def get_kv(key):
    with _lock:
        row = _db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


# ---------------- token file sementara ----------------

def create_token(job_id, path, purpose):
    token = secrets.token_urlsafe(32)
    with _lock:
        _db.execute(
            "INSERT INTO tokens (token, job_id, path, purpose, expires_at) VALUES (?,?,?,?,?)",
            (token, job_id, str(path), purpose, time.time() + config.TOKEN_TTL_SECONDS),
        )
        _db.commit()
    return token


def resolve_token(token):
    with _lock:
        row = _db.execute("SELECT * FROM tokens WHERE token=?", (token,)).fetchone()
    if not row:
        return None
    d = dict(row)
    if d["expires_at"] < time.time():
        delete_token(token)
        return None
    return d


def delete_token(token):
    with _lock:
        _db.execute("DELETE FROM tokens WHERE token=?", (token,))
        _db.commit()


def delete_job_tokens(job_id):
    with _lock:
        _db.execute("DELETE FROM tokens WHERE job_id=?", (job_id,))
        _db.commit()


# ---------------- log biaya ----------------

def append_cost_log(entry):
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}
    with _lock:
        with open(config.COST_LOG, "a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def job_view(job):
    if job is None:
        return None
    v = dict(job)
    v["params"] = json.loads(v.pop("params_json") or "{}")
    v["result"] = json.loads(v.pop("result_json")) if v.get("result_json") else None
    return v
