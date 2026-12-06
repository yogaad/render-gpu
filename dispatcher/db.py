"""Antrean SQLite + token file sementara + log biaya JSONL."""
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
  kind TEXT NOT NULL,               -- asr | render
  status TEXT NOT NULL,             -- queued|preparing|running|done|failed|fallback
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
                       ("cost_source", "TEXT")):
        if _col not in _existing:
            _db.execute(f"ALTER TABLE jobs ADD COLUMN {_col} {_ddl}")
    _db.commit()


def new_job(app, kind, params, material_path=None, dedupe_key=None):
    jid = uuid.uuid4().hex[:12]
    now = time.time()
    with _lock:
        _db.execute(
            "INSERT INTO jobs (id, app, kind, status, params_json, material_path, dedupe_key, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (jid, app, kind, "queued", json.dumps(params or {}), material_path, dedupe_key, now, now),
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


def requeue_stale():
    """Saat service start: job yang tertinggal di status aktif dikembalikan ke antrean."""
    with _lock:
        _db.execute("UPDATE jobs SET status='queued', updated_at=? WHERE status IN ('preparing','running')",
                    (time.time(),))
        _db.commit()


def spent_today_usd():
    start = time.time() - (time.time() % 86400)  # pendekatan UTC; cukup untuk pagar harian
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
