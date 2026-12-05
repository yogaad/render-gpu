"""API render-gpu dispatcher (FastAPI, listen 127.0.0.1:47210).

Endpoint:
- GET  /health
- POST /jobs                      -> antrean job asr|render (Tahap 2 / umum)
- GET  /jobs/{id}                 -> status + hasil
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
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from . import config, db, materials, service

app = FastAPI(title="render-gpu dispatcher")

_worker_started = False


@app.on_event("startup")
def _startup():
    global _worker_started
    if not _worker_started:
        threading.Thread(target=service.run_loop, daemon=True).start()
        _worker_started = True


@app.get("/health")
def health():
    return {"ok": True, "backend": config.RUNPOD_BACKEND, "executor": config.EXECUTOR,
            "transfer_mode": config.TRANSFER_MODE,
            "active_jobs": len(db.active_jobs()),
            "spent_today_usd": round(db.spent_today_usd(), 4)}


@app.post("/jobs", status_code=201)
def create_job(body: dict):
    kind = body.get("kind")
    if kind not in ("asr", "proses", "render"):
        raise HTTPException(400, "kind harus 'asr', 'proses', atau 'render'")
    material = body.get("material_path")
    params = body.get("params") or {}
    if material:
        # Petakan path host volume ytclip -> path container; yang disimpan
        # adalah path ASLI file (streaming langsung, tanpa penyalinan).
        material = str(materials.to_container_path(material))
        if not Path(material).exists():
            raise HTTPException(400, f"material_path tidak ada: {material}")
    if not material and not params.get("source_url"):
        raise HTTPException(400, "wajib material_path atau params.source_url")
    jid = db.new_job(body.get("app", "unknown"), kind, params, material)
    return {"id": jid, "status": "queued"}


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job tidak ditemukan")
    return db.job_view(job)


# ---------------- endpoint file sementara (untuk pod) ----------------

@app.get("/f/{token}")
def download_file(token: str):
    rec = db.resolve_token(token)
    if not rec or rec["purpose"] != "download":
        raise HTTPException(404, "tautan tidak valid atau kedaluwarsa")
    # Streaming LANGSUNG dari path asli file (volume ytclip read-only dsb).
    p = materials.serve_path(rec["path"])
    if not p.exists():
        raise HTTPException(404, "file sudah tidak ada")
    return FileResponse(str(p), filename=p.name)


@app.post("/f/{token}")
async def upload_file(token: str, request: Request):
    rec = db.resolve_token(token)
    if not rec or rec["purpose"] != "upload":
        raise HTTPException(404, "tautan tidak valid atau kedaluwarsa")
    data = await request.body()
    dest = Path(rec["path"])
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
        jid = db.new_job(request.headers.get("x-app", "ytclip"), "asr", params,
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
