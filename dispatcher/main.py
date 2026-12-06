"""API render-gpu dispatcher (FastAPI, listen 127.0.0.1:47210).

Endpoint:
- GET  /health
- POST /jobs                      -> antrean job asr|render (model job resmi
                                     mas 2026-12-06; kind "proses" sudah pensiun)
- GET  /jobs/{id}                 -> status + hasil
- POST /jobs/{id}/cancel          -> batalkan job (antre: langsung cancelled;
                                     berjalan: pod diterminasi, job ditutup
                                     'cancelled' + biaya umur pod tercatat).
                                     Auth: token ASR + x-app pemilik job.
- POST /prewarm                   -> PRE-WARM (mas 2026-12-06 11:52): boot 1 pod
                                     lebih dulu agar job berikutnya tanpa boot;
                                     maks 1 pod, tanpa job 180 dtk -> terminate
                                     + biaya tercatat di ledger queue.db.
                                     Auth: token seperti endpoint ASR + x-app.
- GET  /prewarm                   -> status pre-warm: none|warming|warm
- POST /v1/audio/transcriptions   -> SINKRON, kompatibel OpenAI (Tahap 1, jalur ASR ytclip).
                                     Koneksi ditahan sampai job selesai (kontrak quas:
                                     tanpa 429/503 untuk antre/sibuk). Alias:
                                     /audio/transcriptions, /transcriptions, /
- GET  /f/{token}                 -> pod menarik file job (tautan sementara, token acak,
                                     kedaluwarsa 1 jam). Diekspos publik hanya lewat
                                     nginx /render-jobs/ (menunggu persetujuan diff).
- POST /f/{token}                 -> pod mengunggah hasil balik.
"""
import asyncio
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import config, db, materials, service, validate

app = FastAPI(title="render-gpu dispatcher")

log = logging.getLogger("dispatcher.main")

_worker_started = False


def _caller_app(request, body_app=None):
    """Identitas pemanggil job: header `x-app` (atau field `app` di body).

    Keputusan mas 2026-12-06 10:32: TIDAK ADA default lagi - dulu endpoint
    sinkron melabeli semua pemanggil tanpa header sebagai "ytclip",
    sehingga job orbquoted tercatat sebagai ytclip (temuan trace biaya).
    Tanpa identitas: dicatat "unknown" + peringatan log. Penolakan 400
    hanya bila RG_REQUIRE_X_APP=1, dan saklar itu hanya dinyalakan setelah
    SEMUA pemanggil produksi terverifikasi mengirim x-app sendiri -
    status gerbang 2026-12-06 10:32: ytclip & orbquoted BELUM mengirim,
    jadi bawaannya longgar agar ASR produksi tidak patah.
    """
    app_name = request.headers.get("x-app") or body_app
    if app_name:
        return str(app_name)
    if config.REQUIRE_X_APP:
        raise HTTPException(400, "identitas pemanggil wajib: kirim header x-app")
    log.warning("pemanggil tanpa x-app diterima sebagai 'unknown' "
                "(penegakan RG_REQUIRE_X_APP belum aktif)")
    return "unknown"


@app.on_event("startup")
def _startup():
    global _worker_started
    if not _worker_started:
        threading.Thread(target=service.run_loop, daemon=True).start()
        _worker_started = True


@app.get("/health")
def health():
    return {"ok": True, "version": config.APP_VERSION,
            "deployed_at": config.APP_DEPLOYED_AT,
            "commit_message": config.APP_COMMIT_MESSAGE,
            "commit_url": config.APP_COMMIT_URL,
            "backend": config.RUNPOD_BACKEND, "executor": config.EXECUTOR,
            "transfer_mode": config.TRANSFER_MODE,
            "active_jobs": len(db.active_jobs()),
            "prewarm": service.prewarm_status(),
            "spent_today_usd": round(db.spent_today_usd(), 4),
            "max_job_usd": config.MAX_JOB_USD, "max_day_usd": config.MAX_DAY_USD,
            "require_x_app": config.REQUIRE_X_APP}


@app.post("/jobs", status_code=201)
def create_job(body: dict, request: Request):
    kind = body.get("kind")
    if kind not in ("asr", "render"):
        raise HTTPException(400, "kind harus 'asr' atau 'render' "
                                 "(job 'proses' sudah pensiun per model job resmi)")
    material = body.get("material_path")
    params = body.get("params") or {}
    if material:
        # Petakan path host volume ytclip -> path container; yang disimpan
        # adalah path ASLI file (streaming langsung, tanpa penyalinan).
        material = str(materials.to_container_path(material))
        if not Path(material).exists():
            raise HTTPException(400, f"material_path tidak ada: {material}")
        # Validasi ffprobe SEBELUM job dibuat (mas 2026-12-06 11:01):
        # media valid + durasi > 0 + stream wajib terbaca, else 400 dan
        # pod tidak akan pernah dinyalakan untuk berkas ini.
        validate.validate_media(material, kind)
    if not material and not params.get("source_url"):
        raise HTTPException(400, "wajib material_path atau params.source_url")
    # Batch render 1 sesi pod (Rubick): header x-batch-id menang,
    # lalu params.batch_id dari body (worker mengirim keduanya).
    batch_id = request.headers.get("x-batch-id") or params.get("batch_id")
    if batch_id is not None and (not isinstance(batch_id, str) or not batch_id.strip() or len(batch_id) > 64):
        raise HTTPException(400, "batch_id tidak valid (string tak-kosong, maks 64 karakter)")
    jid = db.new_job(_caller_app(request, body.get("app")), kind, params, material,
                   batch_id=(batch_id.strip() if isinstance(batch_id, str) else None))
    return {"id": jid, "status": "queued"}


@app.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request):
    """Batalkan job GPU (mas 2026-12-06 19:23): job ytclip yang dibatalkan
    user TIDAK boleh meninggalkan job/pod yatim di dispatcher. Hanya
    aplikasi pemilik job (x-app yang sama) yang boleh membatalkan."""
    _check_asr_key(request)
    app_name = _caller_app(request)
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job tidak ditemukan")
    if app_name != "unknown" and job["app"] != app_name:
        raise HTTPException(403, "job ini milik aplikasi lain")
    res = service.request_cancel(job)
    view = db.job_view(res["job"])
    view["cancel_action"] = res["action"]
    code = 202 if res["action"] == "cancelling" else 200
    return JSONResponse(status_code=code, content=view)


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job tidak ditemukan")
    return db.job_view(job)


# ---------------- PRE-WARM (mas, 2026-12-06 11:52) ----------------

@app.post("/prewarm")
async def prewarm(request: Request):
    """Boot 1 pod lebih dulu (dipanggil ytclip saat user membuka halaman
    pilih momen) supaya job asr/render berikutnya memakai pod hangat TANPA
    boot baru. Maks 1 pod: panggilan saat pod sudah hangat/sedang boot =
    no-op sukses yang menyebut pod yang ada. Tanpa job dalam
    RG_PREWARM_IDLE_SECONDS (bawaan 180) -> pod diterminasi otomatis dan
    biayanya tercatat sebagai baris ledger kind='prewarm' di queue.db.
    Auth: token yang sama dengan endpoint transkripsi + identitas x-app."""
    _check_asr_key(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    app_name = _caller_app(request, (body or {}).get("app"))
    res = service.request_prewarm(app_name)
    if res["status"] in ("refused", "cooldown"):
        # Ditolak TANPA boot: cap harian / cap prewarm / cooldown sesudah
        # pre-warm terbuang — badan respons menyebut alasan + angka sisa.
        return JSONResponse(status_code=429, content=res)
    code = 202 if res["status"] == "warming" and not res.get("existing") else 200
    return JSONResponse(status_code=code, content=res)


@app.get("/prewarm")
def prewarm_status(request: Request):
    _check_asr_key(request)
    _caller_app(request)
    return service.prewarm_status()


# ---------------- endpoint file sementara (untuk pod) ----------------

@app.get("/f/{token}")
def download_file(token: str, request: Request):
    rec = db.resolve_token(token)
    if not rec:
        raise HTTPException(404, "tautan tidak valid atau kedaluwarsa")
    if rec["purpose"] == "upload":
        # Kueri offset untuk unggahan RESUME dari pod: berapa byte yang sudah
        # diterima server untuk file `name` di token unggah ini.
        name = Path(request.query_params.get("name", "")).name
        if not name:
            raise HTTPException(400, "parameter name wajib untuk token unggah")
        dest = Path(rec["path"])
        final, part = dest / name, dest / (name + ".part")
        if final.exists():
            return {"name": name, "offset": final.stat().st_size, "complete": True}
        return {"name": name,
                "offset": part.stat().st_size if part.exists() else 0,
                "complete": False}
    if rec["purpose"] != "download":
        raise HTTPException(404, "tautan tidak valid atau kedaluwarsa")
    # Streaming LANGSUNG dari path asli file (volume ytclip read-only dsb).
    p = materials.serve_path(rec["path"])
    if not p.exists():
        raise HTTPException(404, "file sudah tidak ada")
    if config.DOWNLOAD_MODE == "xaccel":
        # Dispatcher hanya memeriksa token; NGINX yang mengirim file dari
        # disk (sendfile) lewat lokasi internal — lihat diff nginx di MD.
        host = materials.to_host_path(p)
        if host is not None:
            return Response(
                content=b"", media_type="application/octet-stream",
                headers={"X-Accel-Redirect": f"{config.XACCEL_PREFIX}{host}",
                         "Content-Disposition": f'attachment; filename="{p.name}"'})
    return FileResponse(str(p), filename=p.name)


@app.post("/f/{token}")
async def upload_file(token: str, request: Request):
    rec = db.resolve_token(token)
    if not rec or rec["purpose"] != "upload":
        raise HTTPException(404, "tautan tidak valid atau kedaluwarsa")
    data = await request.body()
    dest = Path(rec["path"])
    if dest.is_dir() or request.headers.get("x-file-name"):
        # Protokol unggah CHUNK + RESUME (satu uploader per job dari pod):
        # body adalah potongan pada X-Chunk-Offset; server hanya menerima
        # potongan yang offset-nya persis melanjutkan byte yang sudah ada,
        # jadi percobaan ulang MELANJUTKAN, tidak mengulang dari nol.
        name = Path(request.headers.get("x-file-name", "")).name
        if not name:
            raise HTTPException(400, "header X-File-Name wajib")
        try:
            offset = int(request.headers.get("x-chunk-offset", ""))
            total = int(request.headers.get("x-file-size", ""))
        except ValueError:
            raise HTTPException(400, "header X-Chunk-Offset/X-File-Size tidak valid")
        dest.mkdir(parents=True, exist_ok=True)
        final, part = dest / name, dest / (name + ".part")
        if final.exists() and final.stat().st_size == total:
            return {"ok": True, "complete": True, "offset": total, "bytes": total}
        cur = part.stat().st_size if part.exists() else 0
        if offset != cur:
            return JSONResponse(status_code=409,
                                content={"ok": False, "complete": False, "offset": cur})
        with open(part, "ab") as f:
            f.write(data)
        new = cur + len(data)
        if new >= total:
            os.replace(part, final)
            return {"ok": True, "complete": True, "offset": new, "bytes": new}
        return {"ok": True, "complete": False, "offset": new}
    # Token unggah file tunggal (alur lama): tulis utuh, token sekali pakai.
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    db.delete_token(token)
    return {"ok": True, "bytes": len(data)}


# ---------------- transkripsi sinkron (kontrak ytclip) ----------------

def _check_asr_key(request: Request):
    if not config.ASR_KEY:
        return
    auth = request.headers.get("authorization", "")
    if auth == f"Bearer {config.ASR_KEY}" or request.headers.get("x-api-key") == config.ASR_KEY:
        return
    raise HTTPException(401, "GPU_ASR_KEY tidak valid")


async def _transcribe(request: Request):
    _check_asr_key(request)
    form = await request.form()
    upload = form.get("file")
    if upload is None:
        raise HTTPException(400, "field 'file' wajib")
    raw = await upload.read()
    # Validasi ffprobe atas bytes unggahan SEBELUM job/pod apa pun dibuat
    # (mas 2026-12-06 11:01 — berkas bukan-media ditolak 400 di sini,
    # bukan ketahuan belakangan di dalam pod yang terlanjur nyala).
    _suffix = Path(getattr(upload, "filename", None) or "chunk").suffix
    _fd, _tmpname = tempfile.mkstemp(prefix=".validate-", suffix=_suffix,
                                     dir=config.DATA_DIR)
    _tmp = Path(_tmpname)
    try:
        with os.fdopen(_fd, "wb") as _f:
            _f.write(raw)
        validate.validate_media(_tmp, "asr")
    finally:
        _tmp.unlink(missing_ok=True)
    model = form.get("model") or "whisper-large-v3-turbo"
    language = form.get("language")
    response_format = form.get("response_format") or "verbose_json"
    granularities = sorted({v for k, v in form.multi_items()
                            if k.startswith("timestamp_granularities")})

    # Dedupe: worker ytclip bisa mengulang POST yang sama s/d 3x tanpa idempotency key.
    canon = json.dumps({"m": model, "l": language, "f": response_format, "g": granularities},
                       sort_keys=True)
    dedupe_key = hashlib.sha256(raw + canon.encode()).hexdigest()

    job = db.find_by_dedupe(dedupe_key)
    if job is None:
        tmp_dir = Path(config.JOBS_DIR) / f"asr-{dedupe_key[:10]}-{int(time.time())}"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fname = getattr(upload, "filename", None) or "chunk.flac"
        material = tmp_dir / fname
        material.write_bytes(raw)
        params = {"language": language, "model": model,
                  "response_format": response_format,
                  "timestamp_granularities": granularities, "sync_asr": True}
        jid = db.new_job(_caller_app(request), "asr", params,
                         str(material), dedupe_key=dedupe_key)
        job = db.get_job(jid)
    jid = job["id"]

    # Tahan koneksi sampai selesai — JANGAN balas 429/503 selama antre/proses.
    deadline = time.time() + config.TRANSCRIBE_WAIT_TIMEOUT
    while True:
        job = db.get_job(jid)
        if job["status"] == "done":
            result = json.loads(job["result_json"] or "{}")
            transcript = result.get("transcript") or result
            return JSONResponse(transcript)
        if job["status"] in ("fallback", "failed"):
            # Kegagalan terminal (bukan sibuk): balas error agar pemanggil menjalankan fallback-nya.
            raise HTTPException(502, f"GPU ASR tidak tersedia: {job.get('error') or job['status']}")
        if time.time() > deadline:
            # Job tetap berjalan & hasilnya ter-cache; retry pemanggil akan menempel via dedupe.
            raise HTTPException(502, "GPU ASR melebihi batas tunggu sinkron; hasil akan ter-cache untuk retry")
        await asyncio.sleep(2)


@app.post("/v1/audio/transcriptions")
async def transcriptions_v1(request: Request):
    return await _transcribe(request)


@app.post("/audio/transcriptions")
async def transcriptions_alias1(request: Request):
    return await _transcribe(request)


@app.post("/transcriptions")
async def transcriptions_alias2(request: Request):
    return await _transcribe(request)


@app.post("/")
async def transcriptions_root(request: Request):
    return await _transcribe(request)
