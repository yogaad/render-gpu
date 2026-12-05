"""Loop pekerja dispatcher: antrean -> cek biaya -> pod -> proses -> log -> terminate.

Keputusan lifecycle (mas, 2026-12-06): pod langsung diterminasi begitu antrean kosong,
tanpa masa idle. Satu pod memproses beberapa job berurutan selama antrean terisi.
"""
import json
import shutil
import subprocess
import time
from pathlib import Path

import httpx

from . import config, db
from .pod import MockSession, PodError, PodSession
from .runpod import make_client

_client = None
_session = None  # PodSession | MockSession | None


def client():
    global _client
    if _client is None:
        _client = make_client()
    return _client


def _log_job(job, status, pod_seconds=0, cost=0.0, gpu=None, note=None):
    params = json.loads(job["params_json"] or "{}")
    result = {}
    if job.get("result_json"):
        try:
            result = json.loads(job["result_json"])
        except Exception:
            result = {}
    duration = params.get("duration_s")
    if duration is None and isinstance(result.get("transcript"), dict):
        duration = result["transcript"].get("duration")
    db.append_cost_log({
        "job_id": job["id"], "app": job["app"], "kind": job["kind"],
        "video_duration_s": duration, "gpu": gpu or job.get("gpu"),
        "pod_seconds": int(pod_seconds), "cost_usd": round(cost, 4),
        "status": status, "note": note,
    })


def _cleanup_job_files(job):
    """Tautan token selalu dicabut; file bahan di folder job dispatcher dihapus (alur resmi)."""
    db.delete_job_tokens(job["id"])
    mp = job.get("material_path")
    if mp:
        p = Path(mp)
        try:
            if config.JOBS_DIR in p.parents or json.loads(job["params_json"] or "{}").get("cleanup_material"):
                job_dir = p.parent if p.parent.name == job["id"] else None
                if job_dir and job_dir.exists():
                    shutil.rmtree(job_dir, ignore_errors=True)
                elif p.exists():
                    p.unlink()
        except Exception:
            pass


def _prepare_material(job):
    """Alur resmi: server mengunduh bahan ke folder job sementara SEBELUM pod dinyalakan."""
    params = json.loads(job["params_json"] or "{}")
    url = params.get("source_url")
    if job.get("material_path") or not url:
        return True
    db.update_job(job["id"], status="preparing")
    job_dir = Path(config.JOBS_DIR) / job["id"]
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        if "youtube.com" in url or "youtu.be" in url:
            out = job_dir / "source.mp4"
            r = subprocess.run(["yt-dlp", "-f", "bv*+ba/b", "--merge-output-format", "mp4",
                                "-o", str(job_dir / "source.%(ext)s"), url],
                               capture_output=True, text=True, timeout=1800)
            files = sorted(job_dir.glob("source.*"))
            if r.returncode != 0 or not files:
                raise RuntimeError(f"yt-dlp gagal: {r.stderr[-200:]}")
            db.update_job(job["id"], material_path=str(files[0]), status="queued")
        else:
            name = url.split("/")[-1].split("?")[0] or "source.bin"
            dest = job_dir / name
            with httpx.Client(timeout=600, follow_redirects=True) as c:
                with c.stream("GET", url) as resp:
                    resp.raise_for_status()
                    with open(dest, "wb") as f:
                        for chunk in resp.iter_bytes(1 << 20):
                            f.write(chunk)
            db.update_job(job["id"], material_path=str(dest), status="queued")
        return True
    except Exception as e:
        db.update_job(job["id"], status="fallback", error=f"unduh bahan gagal: {e}",
                      finished_at=time.time())
        _log_job(db.get_job(job["id"]), "fallback", note="download_failed")
        _cleanup_job_files(job)
        return False


def _start_session(first_job):
    """Nyalakan pod. A5000 utama; 3090 hanya cadangan job ASR. Probe NVENC untuk render."""
    global _session
    needs_render = first_job["kind"] == "render"
    attempts = []
    if config.EXECUTOR == "mock":
        _session = MockSession(config.GPU_PRIMARY)
        db.set_kv("session_pod", _session.pod_id)
        return _session
    candidates = [(config.GPU_PRIMARY, config.GPU_PRIMARY_RATE)]
    if not needs_render:
        candidates.append((config.GPU_ASR_FALLBACK, config.GPU_ASR_FALLBACK_RATE))
    last_err = None
    for gpu, rate in candidates:
        for host_try in range(2 if needs_render else 1):
            pod_id = None
            try:
                pod_id = client().create_pod(f"{config.POD_NAME_PREFIX}-{int(time.time())}", gpu)
                if not pod_id:
                    raise PodError("create pod tidak mengembalikan id")
                s = PodSession(client(), pod_id, gpu, rate)
                s.wait_ssh()
                if config.POD_BOOTSTRAP:
                    s.bootstrap()
                nvenc_ok = s.probe_nvenc()
                if needs_render and not nvenc_ok:
                    attempts.append(f"{gpu} host {host_try + 1}: NVENC tidak tersedia")
                    s.terminate()
                    continue
                _session = s
                db.set_kv("session_pod", pod_id)
                return s
            except Exception as e:
                last_err = e
                attempts.append(f"{gpu}: {e}")
                if pod_id:
                    try:
                        client().terminate(pod_id)
                    except Exception:
                        pass
    raise PodError(f"semua kandidat GPU gagal: {attempts or last_err}")


def _stop_session():
    global _session
    if _session is not None:
        try:
            _session.terminate()
        except Exception:
            pass
        _session = None
    db.set_kv("session_pod", "")


def _process(job):
    global _session
    # Pagar biaya harian (akumulasi log/db) — pod TIDAK dinyalakan bila melewati batas.
    if db.spent_today_usd() >= config.MAX_DAY_USD:
        db.update_job(job["id"], status="fallback",
                      error=f"batas biaya harian ${config.MAX_DAY_USD} tercapai",
                      finished_at=time.time())
        _log_job(job, "fallback", note="daily_cap")
        _cleanup_job_files(job)
        return
    bal = client().balance()
    if bal is not None and bal < 0.05:
        db.update_job(job["id"], status="fallback",
                      error=f"saldo RunPod terlalu rendah (${bal:.2f})",
                      finished_at=time.time())
        _log_job(job, "fallback", note="low_balance")
        _cleanup_job_files(job)
        return

    if _session is None:
        try:
            _start_session(job)
        except PodError as e:
            db.update_job(job["id"], status="fallback", error=str(e), finished_at=time.time())
            _log_job(job, "fallback", note="pod_start_failed")
            _cleanup_job_files(job)
            return

    db.update_job(job["id"], status="running", pod_id=_session.pod_id, gpu=_session.gpu)
    turn_start = _session.elapsed_s
    budget_s = config.MAX_JOB_USD / max(_session.rate, 0.01) * 3600
    try:
        result = _session.run_job(db.get_job(job["id"]), budget_s)
        pod_seconds = _session.elapsed_s - turn_start
        cost = pod_seconds / 3600.0 * _session.rate
        db.update_job(job["id"], status="done", result_json=json.dumps(result),
                      cost_usd=cost, pod_seconds=int(pod_seconds), finished_at=time.time())
        _log_job(db.get_job(job["id"]), "success", pod_seconds, cost)
    except Exception as e:
        pod_seconds = _session.elapsed_s - turn_start
        cost = pod_seconds / 3600.0 * _session.rate
        db.update_job(job["id"], status="fallback", error=str(e)[:500],
                      cost_usd=cost, pod_seconds=int(pod_seconds), finished_at=time.time())
        _log_job(db.get_job(job["id"]), "fallback", pod_seconds, cost, note="pod_error")
        _stop_session()  # pod bermasalah -> jangan dipakai job berikutnya
    _cleanup_job_files(job)


def run_loop():
    db.requeue_stale()
    stale_pod = db.get_kv("session_pod")
    if stale_pod:  # pod sisa sesi sebelumnya (crash) -> terminasi; sisanya urusan reaper
        try:
            client().terminate(stale_pod)
        except Exception:
            pass
        db.set_kv("session_pod", "")
    while True:
        try:
            job = db.next_queued_job()
            if job is None:
                if _session is not None:
                    _stop_session()  # antrean kosong -> terminate sekarang (tanpa idle)
                time.sleep(2)
                continue
            if job["status"] == "preparing" or (job.get("params_json") and
                                                json.loads(job["params_json"] or "{}").get("source_url")
                                                and not job.get("material_path")):
                if not _prepare_material(job):
                    continue
                job = db.get_job(job["id"])
                if job is None or job["status"] == "fallback":
                    continue
            _process(job)
        except Exception:
            time.sleep(3)
