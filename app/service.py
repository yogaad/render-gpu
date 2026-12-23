"""Loop dispatcher: kirim job antre ke RunPod Serverless, pantau status,
catat biaya, tegakkan batas biaya, batalkan, dan bersihkan file lama."""
import json
import logging
import shutil
import time
from pathlib import Path

from . import config, db
from .runpod import RunPodError, client

log = logging.getLogger("render-gpu")

_first_progress = {}        # job id -> waktu pertama terlihat IN_PROGRESS
_last_cleanup = 0.0


def rate_for(gpu):
    """Tarif $/jam GPU ini. GPU tak dikenal atau belum diketahui pakai tarif tertinggi."""
    if gpu and gpu.upper().startswith("CPU"):
        return config.CPU_RATE_USD_HR
    if gpu:
        g = gpu.lower()
        # nama terpanjang dulu supaya "RTX A4000" tidak ketukar dengan "RTX 4000 Ada"
        for name in sorted(config.GPU_RATES, key=len, reverse=True):
            if name.lower() in g:
                return config.GPU_RATES[name]
    return config.GPU_RATE_USD_HR


def cost_of(exec_s, gpu=None):
    """Estimasi biaya: waktu kerja + idle timeout worker, tarif GPU yang dipakai."""
    return round((exec_s + config.IDLE_TIMEOUT_S) * rate_for(gpu) / 3600, 4)


def max_exec_s():
    return config.MAX_JOB_USD / config.GPU_RATE_USD_HR * 3600 - config.IDLE_TIMEOUT_S


def is_fallback(gpu):
    """True bila job jalan di GPU di luar daftar GPU murah (RG_GPU_PRIORITY)."""
    if not gpu or not config.GPU_PRIORITY or gpu.upper().startswith("CPU"):
        return False
    g = gpu.lower()
    return not any(p.lower() in g for p in config.GPU_PRIORITY)


def _finish(job, status, **fields):
    fields.setdefault("progress_note", None)
    db.update_job(job["id"], status=status, finished_at=time.time(), **fields)
    db.delete_job_tokens(job["id"])
    _first_progress.pop(job["id"], None)
    if status == "done":
        db.first_job_done(job["app"])


def dispatch(job):
    jid = job["id"]
    params = json.loads(job["params_json"] or "{}")
    inp = {"job_id": jid, "kind": job["kind"], "params": params}
    if job["material_path"]:
        token = db.create_token(jid, job["material_path"], "download")
        inp["material_url"] = f"{config.PUBLIC_BASE}/{token}"
        inp["material_name"] = Path(job["material_path"]).name
    if job["kind"] != "asr":
        out = config.RESULTS_DIR / jid
        out.mkdir(parents=True, exist_ok=True)
        inp["upload_url"] = f"{config.PUBLIC_BASE}/{db.create_token(jid, out, 'upload')}"
    t0 = time.time()
    cpu = db.uses_cpu(job["app"])
    ep = config.endpoint_for(job["app"], cpu=cpu)
    try:
        rid = client(ep).run(inp, max_exec_s())
    except RunPodError as e:
        log.warning("job %s ditolak RunPod: %s", jid, e)
        _finish(job, "fallback", error=f"gagal kirim ke RunPod: {e}")
        return
    extra = {"gpu": "CPU"} if config.is_cpu_endpoint(ep) else {}
    db.update_job(jid, status="running", runpod_id=rid, endpoint_id=ep, started_at=time.time(), **extra,
                  dispatch_s=round(time.time() - t0, 2), progress=None,
                  progress_note="nunggu worker RunPod", error=None)


def poll(job):
    jid, rid = job["id"], job["runpod_id"]
    if job["cancel_requested"]:
        try:
            client(job.get("endpoint_id")).cancel(rid)
        except RunPodError as e:
            log.warning("batal job %s di RunPod gagal: %s", jid, e)
        # Acknowledgement is not a terminal state. Read provider status even if cancel failed.
    try:
        st = client(job.get("endpoint_id")).status(rid)
    except RunPodError as e:
        log.warning("status job %s gagal dibaca: %s", jid, e)
        # RunPod hanya menyimpan status job async ±30 menit setelah selesai. Tanpa batas ini job yang
        # hilang tetap "running" selamanya dan memakan slot MAX_IN_FLIGHT.
        if time.time() - (job["started_at"] or job["created_at"]) > max_exec_s() + 3600:
            try:
                client(job.get("endpoint_id")).cancel(rid)      # jaga-jaga masih antre di RunPod
            except RunPodError:
                pass
            _finish(job, "failed", error=f"status job hilang di RunPod: {e}")
        return
    s = st.get("status")
    out = st.get("output")
    fields = {}
    if st.get("delayTime") is not None:
        fields["delay_s"] = round(st["delayTime"] / 1000, 1)
    if s == "IN_PROGRESS":
        first = _first_progress.setdefault(jid, time.time())
        exec_s = time.time() - first
        fields["exec_s"] = round(exec_s, 1)
        if isinstance(out, dict) and out.get("gpu") and not config.is_cpu_endpoint(job.get("endpoint_id")):
            fields["gpu"] = out["gpu"]
        fields["cost_usd"] = cost_of(exec_s, fields.get("gpu") or job["gpu"])
        if isinstance(out, dict) and "progress" in out:
            fields["progress"] = out["progress"]
            fields["progress_note"] = out.get("note")
        elif job["progress"] is None:
            fields["progress"] = 0.0
            fields["progress_note"] = None
        db.update_job(jid, **fields)
        if exec_s > max_exec_s() + 30:      # pengaman bila policy RunPod tidak memotong
            db.update_job(jid, cancel_requested=1,
                          error=f"melewati batas biaya ${config.MAX_JOB_USD:.2f} per job")
        return
    if s == "IN_QUEUE":
        if fields:
            db.update_job(jid, **fields)
        return
    # CANCELLED tidak selalu membawa executionTime: pakai waktu kerja terakhir yang terlihat
    exec_s = (st.get("executionTime") or 0) / 1000 or job.get("exec_s") or 0
    if isinstance(out, dict) and out.get("gpu") and not config.is_cpu_endpoint(job.get("endpoint_id")):
        fields["gpu"] = out["gpu"]
    if isinstance(out, dict) and "nvenc" in out:
        fields["nvenc"] = int(bool(out["nvenc"]))
    gpu = fields.get("gpu") or job["gpu"]
    fields.update(exec_s=round(exec_s, 1), cost_usd=cost_of(exec_s, gpu) if exec_s else 0)
    if s == "COMPLETED" and isinstance(out, dict) and not out.get("error"):
        missing = [o["file"] for o in out.get("outputs") or []
                   if not (config.RESULTS_DIR / jid / o["file"]).is_file()]
        if missing:
            _finish(job, "failed", error=f"file hasil tidak sampai ke server: {missing}",
                    result_json=json.dumps(out), **fields)
        else:
            _finish(job, "done", progress=1.0, progress_note=None,
                    result_json=json.dumps(out), **fields)
    elif s in ("FAILED", "TIMED_OUT", "COMPLETED"):
        err = (out or {}).get("error") if isinstance(out, dict) else None
        err = err or st.get("error") or s
        if s == "TIMED_OUT":
            err = f"worker melewati batas waktu ({err})"
        _finish(job, "failed", error=str(err)[:3000],
                result_json=json.dumps(out) if out else None, **fields)
    elif s == "CANCELLED":
        err = job.get("error") or "dibatalkan di RunPod"
        # dibatalkan server karena batas biaya = gagal, bukan batal oleh user
        _finish(job, "failed" if err.startswith("melewati batas biaya") else "cancelled", error=err, **fields)


def _committed_usd(running):
    """Biaya hari ini + perkiraan biaya job yang sedang jalan."""
    total = db.spent_since(db.day_start())
    for j in running:
        total += max(j.get("cost_usd") or 0, cost_of(j.get("est_s") or 0))
    return total


def tick():
    running = db.jobs_with_status("running")
    for job in running:
        poll(job)
    running = db.jobs_with_status("running")
    for job in db.jobs_with_status("queued"):
        if job["cancel_requested"]:
            _finish(job, "cancelled", error="dibatalkan saat antre")
            continue
        if len(running) >= config.MAX_IN_FLIGHT:
            break
        need = cost_of(job["est_s"] or 0)
        limit = config.MAX_DAY_USD * (10 if db.project_cloud('limit-lebih') else 1)
        if _committed_usd(running) + need > limit:
            _finish(job, "fallback",
                    error=f"batas biaya harian ${limit:.2f} tercapai")
            continue
        dispatch(job)
        running = db.jobs_with_status("running")
    cleanup()


def cleanup(force=False):
    """Hapus bundel, unggahan, dan hasil job yang selesai > RG_KEEP_DAYS hari.
    File di volume project lain (mis. ytclip) tidak pernah disentuh."""
    global _last_cleanup
    if not force and time.time() - _last_cleanup < 3600:
        return
    _last_cleanup = time.time()
    for job in db.finished_before(time.time() - config.KEEP_DAYS * 86400):
        for d in (config.JOBS_DIR / job["id"], config.RESULTS_DIR / job["id"]):
            shutil.rmtree(d, ignore_errors=True)
        db.delete_job_tokens(job["id"])


def request_cancel(job):
    if job["status"] not in db.ACTIVE:
        return "already_finished"
    db.update_job(job["id"], cancel_requested=1)
    # Only tick knows whether dispatch is already in flight.
    return "cancelling"


def run_loop():
    while True:
        try:
            tick()
        except Exception:
            log.exception("loop dispatcher error")
        time.sleep(config.POLL_SECONDS)
