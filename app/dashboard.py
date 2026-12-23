"""Data dashboard: antrean + riwayat hari ini, biaya, project, GPU & fallback."""
import json
import time
from collections import defaultdict

from . import config, db, service
from .runpod import RunPodError, client

_cache = {}


def _cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        val = fn()
    except (RunPodError, Exception) as e:          # dashboard tetap tampil walau RunPod error
        val = {"error": str(e)[:200]}
    _cache[key] = (time.time(), val)
    return val


def _job_row(j):
    result = json.loads(j["result_json"]) if j.get("result_json") else {}
    return {"id": j["id"], "app": j["app"], "kind": j["kind"], "label": j["label"],
            "status": j["status"], "gpu": j["gpu"], "fallback": service.is_fallback(j["gpu"]),
            "progress": j["progress"], "note": j["progress_note"], "error": j["error"],
            "dispatch_s": j["dispatch_s"], "delay_s": j["delay_s"], "exec_s": j["exec_s"],
            "est_s": j["est_s"], "cost_usd": j["cost_usd"] or 0,
            "created_at": j["created_at"], "started_at": j["started_at"],
            "finished_at": j["finished_at"], "source": j.get("source") or "server",
            "nvenc": None if j.get("nvenc") is None else bool(j["nvenc"]),
            "outputs": [o.get("file") for o in result.get("outputs") or []]}


def _is_down(j):
    """Job yang menandai RunPod tidak melayani: antre terlalu lama, atau gagal/timeout
    sebelum dapat GPU."""
    if (j["delay_s"] or 0) > config.DOWN_DELAY_S:
        return True
    return j["status"] in ("failed", "timeout") and not j["gpu"] and not j["exec_s"]


def down_periods(jobs, start, end):
    """Gabungkan periode down (mulai kirim sampai dapat GPU / berhenti) di rentang [start, end)."""
    spans = []
    for j in jobs:
        if not _is_down(j):
            continue
        a = j["created_at"]
        b = a + j["delay_s"] if j["delay_s"] else (j["finished_at"] or a)
        a, b = max(a, start), min(b, end)
        if b > a:
            spans.append([a, b])
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [{"from": round(a), "to": round(b), "minutes": round((b - a) / 60, 1)} for a, b in merged]


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def build():
    now = time.time()
    today = db.day_start(now)
    week = today - 6 * 86400
    jobs = db.jobs_since(week)
    jobs_today = [j for j in jobs if j["created_at"] >= today or j["status"] in db.ACTIVE]

    # antrean: yang jalan dulu, lalu antre (urut masuk), lalu riwayat terbaru
    running = sorted([j for j in jobs_today if j["status"] == "running"],
                     key=lambda j: j["started_at"] or j["created_at"])
    queued = sorted([j for j in jobs_today if j["status"] == "queued"], key=lambda j: j["created_at"])
    history = [j for j in jobs_today if j["status"] not in db.ACTIVE]
    rows = []
    t_free = now + sum(max((j["est_s"] or 0) - (j["exec_s"] or 0), 0) for j in running)
    for j in running:
        rows.append(_job_row(j))
    for pos, j in enumerate(queued, 1):
        r = _job_row(j)
        r["queue_pos"] = pos
        r["eta_start"] = t_free
        t_free += j["est_s"] or 0
        rows.append(r)
    rows += [_job_row(j) for j in history[:50]]

    finished_today = [j for j in jobs if (j["finished_at"] or 0) >= today]
    cost_today = sum(j["cost_usd"] or 0 for j in finished_today)
    queue_need = sum(service.cost_of(j["est_s"] or 0) for j in queued)
    done_today = [j for j in finished_today if j["status"] == "done"]
    est_err = [abs(j["exec_s"] - j["est_s"]) / j["est_s"] for j in done_today
               if j["est_s"] and j["exec_s"]]

    # per project (7 hari)
    projects = defaultdict(lambda: {"today": 0, "week": 0, "cost_today": 0.0,
                                    "cost_week": 0.0, "exec": [], "last": None})
    for j in jobs:
        p = projects[j["app"]]
        p["week"] += 1
        p["cost_week"] += j["cost_usd"] or 0
        if j["created_at"] >= today:
            p["today"] += 1
            p["cost_today"] += j["cost_usd"] or 0
        if j["status"] == "done" and j["exec_s"]:
            p["exec"].append(j["exec_s"])
        if p["last"] is None or j["created_at"] > p["last"]["at"]:
            p["last"] = {"at": j["created_at"], "label": j["label"]}
    switches = {p["app"]: p for p in db.all_projects()}
    for name in switches:                 # project yang render lokal tetap muncul
        projects[name]
    project_rows = sorted(({"app": k, "today": v["today"], "week": v["week"],
                            "cost_today": round(v["cost_today"], 4),
                            "cost_week": round(v["cost_week"], 4),
                            "avg_exec_s": _avg(v["exec"]), "last": v["last"],
                            "cloud": bool(switches.get(k, {}).get("cloud")),
                            "first_auto": bool(switches.get(k, {}).get("first_auto")),
                            "cpu": db.uses_cpu(k, switches.get(k) or {}),
                            "cpu_available": bool(config.cpu_endpoint_for(k)),
                            "last_check_at": switches.get(k, {}).get("last_check_at")}
                           for k, v in projects.items()),
                          key=lambda r: (-r["cost_week"], r["app"]))

    # GPU hari ini
    gpus = defaultdict(lambda: {"jobs": 0, "fallback": False})
    for j in jobs_today:
        if j["gpu"]:
            gpus[j["gpu"]]["jobs"] += 1
            gpus[j["gpu"]]["fallback"] = service.is_fallback(j["gpu"])

    # biaya 7 hari per tanggal WIB
    days = []
    for i in range(6, -1, -1):
        start = today - i * 86400
        end = start + 86400
        dj = [j for j in jobs if start <= j["created_at"] < end]
        down = down_periods(jobs, start, end)
        days.append({"day": time.strftime("%Y-%m-%d", time.gmtime(start + 7 * 3600)),
                     "cost": round(sum(j["cost_usd"] or 0 for j in jobs
                                       if start <= (j["finished_at"] or 0) < end), 4),
                     "jobs": len(dj),
                     "failed": sum(1 for j in dj if j["status"] in ("failed", "fallback", "timeout")),
                     "avg_delay_s": _avg([j["delay_s"] for j in dj]),
                     "avg_exec_s": _avg([j["exec_s"] for j in dj]),
                     "libx264_jobs": sum(1 for j in dj if j.get("nvenc") == 0),
                     "down_minutes": round(sum(d["minutes"] for d in down), 1),
                     "down": down})

    balance = _cached("balance", 60, lambda: {"usd": client().balance()})
    health = _cached("health", 10, lambda: client().health())
    bal = balance.get("usd")
    return {
        "now": now,
        "totals": {
            "running": len(running), "queued": len(queued),
            "done_today": len(done_today),
            "failed_today": sum(1 for j in finished_today if j["status"] in ("failed", "fallback")),
            "cost_today": round(cost_today, 4),
            "gpu_s_today": round(sum(j["exec_s"] or 0 for j in finished_today), 1),
            "avg_dispatch_s": _avg([j["dispatch_s"] for j in finished_today]),
            "avg_delay_s": _avg([j["delay_s"] for j in finished_today]),
            "est_error_pct": round(100 * sum(est_err) / len(est_err)) if est_err else None,
            "queue_need_usd": round(queue_need, 4),
        },
        "limits": {"job_usd": config.MAX_JOB_USD, "day_usd": config.MAX_DAY_USD},
        "balance": {"usd": bal, "hours_left": round(bal / config.GPU_RATE_USD_HR, 1)
                    if isinstance(bal, (int, float)) else None},
        "endpoint": health,
        "setup": {"endpoints": {"default": config.ENDPOINT_ID, **config.ENDPOINTS}, "cpu_endpoints": ({"default": config.CPU_ENDPOINT_ID} if config.CPU_ENDPOINT_ID else {}) | config.CPU_ENDPOINTS, "cpu_rate_usd_hr": config.CPU_RATE_USD_HR, "rate_usd_hr": config.GPU_RATE_USD_HR, "down_delay_s": config.DOWN_DELAY_S, "gpu_priority": config.GPU_PRIORITY,
                  "idle_s": config.IDLE_TIMEOUT_S, "backend": config.RUNPOD_BACKEND},
        "jobs": rows,
        "projects": project_rows,
        "gpus": [{"gpu": k, **v} for k, v in sorted(gpus.items(), key=lambda x: -x[1]["jobs"])],
        "days": days,
    }
