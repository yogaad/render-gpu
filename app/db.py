"""Antrean SQLite + token file sementara."""
import json
import secrets
import sqlite3
import threading
import time
import uuid

from . import config

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  app TEXT NOT NULL,                -- nama project pengirim (header x-app)
  kind TEXT NOT NULL,               -- bundle | render | asr
  label TEXT,
  status TEXT NOT NULL,             -- queued|running|done|failed|cancelled|fallback
  params_json TEXT NOT NULL DEFAULT '{}',
  material_path TEXT,
  result_json TEXT,
  error TEXT,
  runpod_id TEXT,
  gpu TEXT,
  progress REAL,
  progress_note TEXT,
  dispatch_s REAL,                  -- lama panggilan /run ke RunPod
  delay_s REAL,                     -- antre di RunPod + boot worker
  exec_s REAL,                      -- waktu kerja worker
  est_s REAL,                       -- estimasi durasi saat job masuk
  cost_usd REAL DEFAULT 0,
  batch_id TEXT,
  dedupe_key TEXT,
  cancel_requested INTEGER DEFAULT 0,
  source TEXT DEFAULT 'server',     -- server | external (dicatat dari luar, mis. GitHub Actions)
  nvenc INTEGER,                    -- 1 NVENC jalan di worker, 0 jatuh ke libx264
  created_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS jobs_created ON jobs(created_at);
CREATE TABLE IF NOT EXISTS tokens (
  token TEXT PRIMARY KEY,
  job_id TEXT NOT NULL,
  path TEXT NOT NULL,
  purpose TEXT NOT NULL,            -- download | upload
  expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
  app TEXT PRIMARY KEY,             -- nama project (sama dengan header x-app)
  cloud INTEGER NOT NULL DEFAULT 0, -- saklar render cloud: 1 = kirim ke RunPod, 0 = render lokal
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  last_check_at REAL,               -- terakhir project tanya status saklar
  first_auto INTEGER NOT NULL DEFAULT 0, -- 1 = saklar nyala otomatis untuk job pertama, mati sendiri setelah job itu selesai
  cpu_only INTEGER                  -- saklar GPU / CPU only: 1 = CPU, 0 = GPU, NULL = CPU bila project punya endpoint CPU
);
"""

ACTIVE = ("queued", "running")


MIGRATIONS = {"source": "TEXT DEFAULT 'server'", "nvenc": "INTEGER", "endpoint_id": "TEXT"}


def _conn():
    c = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    cols = {r["name"] for r in c.execute("PRAGMA table_info(jobs)")}
    for col, typ in MIGRATIONS.items():          # database lama dari versi sebelumnya
        if col not in cols:
            c.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
    pcols = {r["name"] for r in c.execute("PRAGMA table_info(projects)")}
    if "first_auto" not in pcols:
        c.execute("ALTER TABLE projects ADD COLUMN first_auto INTEGER NOT NULL DEFAULT 0")
    if "cpu_only" not in pcols:
        c.execute("ALTER TABLE projects ADD COLUMN cpu_only INTEGER")
    c.commit()
    return c


_db = _conn()


def _all(sql, args=()):
    with _lock:
        return [dict(r) for r in _db.execute(sql, args).fetchall()]


def _one(sql, args=()):
    rows = _all(sql, args)
    return rows[0] if rows else None


def _exec(sql, args=()):
    with _lock:
        _db.execute(sql, args)
        _db.commit()


def new_id():
    return uuid.uuid4().hex[:12]


def new_job(app, kind, params=None, material_path=None, label=None,
            batch_id=None, dedupe_key=None, est_s=None, jid=None):
    jid = jid or new_id()
    now = time.time()
    _exec("INSERT INTO jobs (id, app, kind, label, status, params_json, material_path,"
          " batch_id, dedupe_key, est_s, created_at, updated_at)"
          " VALUES (?,?,?,?,'queued',?,?,?,?,?,?,?)",
          (jid, app, kind, label, json.dumps(params or {}), material_path,
           batch_id, dedupe_key, est_s, now, now))
    return jid


EXTERNAL_STATUS = ("done", "failed", "cancelled", "timeout")


def record_external(rec):
    """Catat job RunPod yang dikirim dari luar server (mis. GitHub Actions).
    Kunci unik: runpod_id, jadi kirim ulang log yang sama tidak menggandakan job."""
    old = _one("SELECT id FROM jobs WHERE runpod_id=?", (rec["runpod_id"],))
    jid = old["id"] if old else new_id()
    created = float(rec["submitted_at"])
    delay = rec.get("delay_s")
    exe = rec.get("exec_s")
    started = created + delay if delay is not None else None
    finished = rec.get("finished_at") or (started + (exe or 0) if started is not None else time.time())
    fields = {"app": rec["app"], "kind": rec.get("kind") or "bundle", "label": rec.get("label"),
              "status": rec["status"], "runpod_id": rec["runpod_id"], "gpu": rec.get("gpu"),
              "delay_s": delay, "exec_s": exe, "cost_usd": rec.get("cost_usd") or 0,
              "error": rec.get("error"), "nvenc": None if rec.get("nvenc") is None else int(bool(rec["nvenc"])),
              "result_json": json.dumps({"outputs": [{"file": f} for f in rec.get("outputs") or []]}),
              "source": "external", "progress": 1.0 if rec["status"] == "done" else None,
              "created_at": created, "started_at": started, "finished_at": finished,
              "updated_at": time.time()}
    with _lock:
        if old:
            cols = ", ".join(f"{k}=?" for k in fields)
            _db.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), jid))
        else:
            fields["id"] = jid
            fields["params_json"] = json.dumps(rec.get("params") or {})
            q = ",".join("?" * len(fields))
            _db.execute(f"INSERT INTO jobs ({','.join(fields)}) VALUES ({q})", tuple(fields.values()))
        _db.commit()
    if rec["status"] == "done":
        first_job_done(rec["app"])
    return jid, not old


def get_job(jid):
    return _one("SELECT * FROM jobs WHERE id=?", (jid,))


def update_job(jid, **fields):
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k}=?" for k in fields)
    _exec(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), jid))


def jobs_with_status(*statuses):
    q = ",".join("?" * len(statuses))
    return _all(f"SELECT * FROM jobs WHERE status IN ({q}) ORDER BY created_at", statuses)


def jobs_since(ts):
    return _all("SELECT * FROM jobs WHERE created_at>=? OR status IN ('queued','running')"
                " ORDER BY created_at DESC", (ts,))


def find_by_dedupe(key, ttl=3600):
    return _one("SELECT * FROM jobs WHERE dedupe_key=? AND created_at>=? AND status IN"
                " ('queued','running','done') ORDER BY created_at DESC LIMIT 1",
                (key, time.time() - ttl))


def avg_exec_s(app, kind, limit=10):
    rows = _all("SELECT exec_s FROM jobs WHERE app=? AND kind=? AND status='done'"
                " AND exec_s>0 ORDER BY finished_at DESC LIMIT ?", (app, kind, limit))
    return sum(r["exec_s"] for r in rows) / len(rows) if rows else None


def day_start(ts=None):
    """Awal hari WIB (UTC+7) dalam epoch."""
    ts = ts or time.time()
    return ts - ((ts + 7 * 3600) % 86400)


def spent_since(ts):
    row = _one("SELECT COALESCE(SUM(cost_usd),0) s FROM jobs WHERE finished_at>=?", (ts,))
    return float(row["s"])


def finished_before(ts):
    return _all("SELECT * FROM jobs WHERE finished_at IS NOT NULL AND finished_at<?", (ts,))


# ---------------- token file sementara ----------------

def create_token(job_id, path, purpose):
    token = secrets.token_urlsafe(32)
    _exec("INSERT INTO tokens (token, job_id, path, purpose, expires_at) VALUES (?,?,?,?,?)",
          (token, job_id, str(path), purpose, time.time() + config.TOKEN_TTL_SECONDS))
    return token


def resolve_token(token):
    rec = _one("SELECT * FROM tokens WHERE token=?", (token,))
    if rec and rec["expires_at"] < time.time():
        delete_job_tokens(rec["job_id"])
        return None
    return rec


def delete_job_tokens(job_id):
    _exec("DELETE FROM tokens WHERE job_id=?", (job_id,))


def job_view(job):
    v = dict(job)
    v["params"] = json.loads(v.pop("params_json") or "{}")
    v["result"] = json.loads(v.pop("result_json")) if v.get("result_json") else None
    v.pop("dedupe_key", None)
    return v


# ---------------- saklar render cloud per project ----------------

def get_project(app):
    return _one("SELECT * FROM projects WHERE app=?", (app,))


def check_project(app):
    """Dipanggil saat project tanya saklar: daftarkan kalau belum ada. Project baru mulai
    dengan saklar nyala untuk job pertama (RG_NEW_PROJECT_CLOUD=1), lalu mati sendiri
    setelah job pertama selesai; setelah itu pemilik yang mengatur."""
    now = time.time()
    first = 1 if config.NEW_PROJECT_CLOUD else 0
    with _lock:
        cur = _db.execute("INSERT OR IGNORE INTO projects(app,cloud,created_at,updated_at,"
                          "last_check_at,first_auto) VALUES(?,?,?,?,?,?)",
                          (app, first, now, now, now, first))
        new = cur.rowcount == 1
        if not new:
            _db.execute("UPDATE projects SET last_check_at=? WHERE app=?", (now, app))
        _db.commit()
    return get_project(app), new


def set_cloud(app, on):
    now = time.time()
    with _lock:
        _db.execute("INSERT INTO projects(app,cloud,created_at,updated_at,first_auto) VALUES(?,?,?,?,0) "
                    "ON CONFLICT(app) DO UPDATE SET cloud=excluded.cloud, updated_at=excluded.updated_at,"
                    " first_auto=0", (app, int(bool(on)), now, now))
        _db.commit()
    return get_project(app)


def set_cpu(app, on):
    now = time.time()
    with _lock:
        _db.execute("INSERT INTO projects(app,cloud,created_at,updated_at,first_auto,cpu_only) "
                    "VALUES(?,0,?,?,0,?) ON CONFLICT(app) DO UPDATE SET "
                    "cpu_only=excluded.cpu_only, updated_at=excluded.updated_at",
                    (app, now, now, int(bool(on))))
        _db.commit()
    return get_project(app)


def uses_cpu(app, project=None):
    """True bila job project ini dikirim ke endpoint CPU."""
    if not config.cpu_endpoint_for(app):
        return False
    p = project if project is not None else get_project(app)
    v = p.get("cpu_only") if p else None
    return True if v is None else bool(v)


def first_job_done(app):
    """Job pertama project baru selesai: matikan saklar yang tadi nyala otomatis."""
    with _lock:
        cur = _db.execute("UPDATE projects SET cloud=0, first_auto=0, updated_at=? "
                          "WHERE app=? AND first_auto=1", (time.time(), app))
        _db.commit()
    return cur.rowcount == 1


def all_projects():
    return _all("SELECT * FROM projects")


def project_cloud(app):
    row=_db.execute('SELECT cloud FROM projects WHERE app=?',(app,)).fetchone()
    return bool(row and row[0])
