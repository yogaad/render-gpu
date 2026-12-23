"""API + dashboard render-gpu (FastAPI, port 47210).

Dashboard      GET  /                       satu halaman: antrean, biaya, project
               GET  /api/dashboard          data dashboard (JSON)
Job            POST /jobs                   job render|asr|bundle dari file di server
               POST /jobs/bundle            unggah bundel project (.tar.gz) + perintah render
               GET  /jobs/{id}              status + hasil
               POST /jobs/{id}/cancel       batalkan
               POST /jobs/{id}/retry        kirim ulang job dengan bahan yang sama
               GET  /jobs/{id}/files/{name} unduh file hasil
ASR (ytclip)   POST /v1/audio/transcriptions  sinkron, kompatibel OpenAI
Worker         GET/POST /f/{token}          tautan sementara tarik bahan / unggah hasil
               GET  /health
"""
import asyncio
import contextlib
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from . import admin, config, dashboard, db, media, service

STATIC = Path(__file__).parent / "static"
KINDS = ("bundle", "render", "asr")


@contextlib.asynccontextmanager
async def lifespan(_app):
    threading.Thread(target=service.run_loop, daemon=True).start()
    yield


app = FastAPI(title="render-gpu", lifespan=lifespan)

# Akses lewat domain publik (nginx menambah header X-RG-Public: 1, lihat deploy/nginx-rungpu.conf):
# - dashboard (/, /api/dashboard) dan /health ringkas: bisa dilihat siapa saja
# - /admin/* (login pengaturan) terbuka, dijaga password + batas percobaan
# - /f/ (tautan worker) terbuka, dijaga token sekali pakai
# - saklar cloud dan aksi job dari dashboard: butuh login admin (cookie)
# - API project lain: wajib kunci RG_API_KEY (atau login admin)
PUBLIC_HIDDEN = re.compile(r"^/(docs|redoc|openapi\.json)$")
PUBLIC_OPEN = re.compile(r"^/(|api/dashboard|health|admin/(login|logout|status))$")


def _same_origin(request):
    origin = request.headers.get("origin")
    if not origin:
        return True
    return origin.split("://", 1)[-1] == request.headers.get("host", "")


@app.middleware("http")
async def public_guard(request: Request, call_next):
    if not admin.is_public(request):
        return await call_next(request)
    path = request.url.path
    if path.startswith("/f/") or (PUBLIC_OPEN.match(path) and request.method in ("GET", "POST", "HEAD")):
        return await call_next(request)
    if PUBLIC_HIDDEN.match(path):
        return JSONResponse(status_code=404, content={"detail": "tidak tersedia lewat domain publik"})
    if admin.is_admin(request):
        if request.method != "GET" and not _same_origin(request):
            return JSONResponse(status_code=403, content={"detail": "asal permintaan tidak cocok"})
        return await call_next(request)
    if request.method == "POST" and path.startswith("/projects/"):
        return JSONResponse(status_code=403, content={"detail": "pengaturan terkunci, buka dengan password admin"})
    if not config.API_KEY:
        return JSONResponse(status_code=503,
                            content={"detail": "RG_API_KEY belum diisi, API publik ditutup"})
    try:
        _check_key(request)
    except HTTPException as e:
        return JSONResponse(status_code=e.status_code, content={"detail": e.detail})
    return await call_next(request)


def _check_key(request):
    if not config.API_KEY:
        return
    if (request.headers.get("authorization") == f"Bearer {config.API_KEY}"
            or request.headers.get("x-api-key") == config.API_KEY):
        return
    raise HTTPException(401, "kunci API tidak valid")


def _caller(request, body_app=None):
    return str(request.headers.get("x-app") or body_app or "unknown")[:64]


def _batch_id(request, params):
    b = request.headers.get("x-batch-id") or params.get("batch_id")
    if b is not None and (not isinstance(b, str) or not b.strip() or len(b) > 64):
        raise HTTPException(400, "batch_id tidak valid (string, maks 64 karakter)")
    return b.strip() if b else None


def _new(app_name, kind, params, material, label=None, batch_id=None, jid=None,
         dedupe_key=None):
    if kind == "asr" and not config.ASR_ENABLED:
        raise HTTPException(503, "ASR GPU nonaktif (RG_ASR_ENABLED=0)")
    return db.new_job(app_name, kind, params, material and str(material), label=label,
                      batch_id=batch_id, jid=jid, dedupe_key=dedupe_key,
                      est_s=db.avg_exec_s(app_name, kind))


# ---------------- dashboard ----------------

@app.get("/", response_class=HTMLResponse)
def dashboard_page():
    return (STATIC / "dashboard.html").read_text()


@app.get("/api/dashboard")
def dashboard_data(request: Request):
    data = dashboard.build()
    if not admin.is_admin(request):
        # tampilan publik: tanpa tautan unduh hasil render
        data = {**data, "jobs": [{**j, "outputs": []} for j in data["jobs"]]}
    return data


# ---------------- kunci pengaturan ----------------

@app.get("/admin/status")
def admin_status(request: Request):
    return {"admin": admin.is_admin(request), "configured": admin.configured(),
            "public": admin.is_public(request),
            "locked_s": admin.locked_for(admin.client_ip(request))}


@app.post("/admin/login")
def admin_login(body: dict, request: Request):
    if not _same_origin(request):
        raise HTTPException(403, "asal permintaan tidak cocok")
    if not admin.configured():
        raise HTTPException(503, "RG_ADMIN_PASSWORD belum diisi di server")
    ok, msg = admin.check_password(admin.client_ip(request), body.get("password", ""))
    if not ok:
        return JSONResponse(status_code=401, content={"detail": msg})
    r = JSONResponse({"admin": True})
    r.set_cookie(admin.COOKIE, admin.make_token(), httponly=True, samesite="strict",
                 secure=request.headers.get("x-forwarded-proto") == "https",
                 max_age=int(config.ADMIN_SESSION_S) if body.get("remember") else None, path="/")
    return r


@app.post("/admin/logout")
def admin_logout():
    r = JSONResponse({"admin": False})
    r.delete_cookie(admin.COOKIE, path="/")
    return r


@app.get("/health")
def health(request: Request):
    if request.headers.get("x-rg-public") == "1":
        try:
            _check_key(request)
            full = bool(config.API_KEY)
        except HTTPException:
            full = False
        if not full:       # tanpa kunci: cukup tanda hidup, tanpa angka biaya
            return {"ok": True, "version": config.APP_VERSION,
                    "api_key_set": bool(config.API_KEY), "endpoint_set": bool(config.ENDPOINT_ID)}
    running = db.jobs_with_status("running")
    queued = db.jobs_with_status("queued")
    return {"ok": True, "version": config.APP_VERSION, "deployed_at": config.APP_DEPLOYED_AT,
            "backend": config.RUNPOD_BACKEND, "endpoint_set": bool(config.ENDPOINT_ID),
            "running": len(running), "queued": len(queued),
            "spent_today_usd": round(db.spent_since(db.day_start()), 4),
            "max_job_usd": config.MAX_JOB_USD, "max_day_usd": config.MAX_DAY_USD,
            "asr_enabled": config.ASR_ENABLED}


# ---------------- saklar render cloud ----------------

APP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _app_name(app_name):
    if not APP_NAME.match(app_name):
        raise HTTPException(400, "nama project tidak valid (huruf, angka, . _ -, maks 64)")
    return app_name


def _cloud_view(p):
    return {"app": p["app"], "cloud": bool(p["cloud"]), "first_auto": bool(p.get("first_auto")),
            "cpu": db.uses_cpu(p["app"], p), "cpu_available": bool(config.cpu_endpoint_for(p["app"])),
            "updated_at": p["updated_at"]}


@app.get("/projects/{app_name}/cloud")
def project_cloud(app_name: str, request: Request):
    """Dipanggil project sebelum render. Project baru otomatis terdaftar dengan saklar mati."""
    _check_key(request)
    p, new = db.check_project(_app_name(app_name))
    return {**_cloud_view(p), "registered_now": new}


@app.post("/projects/{app_name}/cloud")
def set_project_cloud(app_name: str, body: dict):
    """Dipakai saklar di dashboard. Lewat domain publik butuh login admin (dijaga public_guard)."""
    if not isinstance(body.get("cloud"), bool):
        raise HTTPException(400, "isi body: {\"cloud\": true|false}")
    return _cloud_view(db.set_cloud(_app_name(app_name), body["cloud"]))


@app.post("/projects/{app_name}/cpu")
def set_project_cpu(app_name: str, body: dict):
    """Saklar GPU / CPU only di dashboard. CPU hanya bisa dipilih kalau project punya
    endpoint CPU (RG_CPU_ENDPOINTS / RG_CPU_ENDPOINT_ID)."""
    if not isinstance(body.get("cpu"), bool):
        raise HTTPException(400, "isi body: {\"cpu\": true|false}")
    name = _app_name(app_name)
    if body["cpu"] and not config.cpu_endpoint_for(name):
        raise HTTPException(409, "project ini belum punya endpoint CPU (isi RG_CPU_ENDPOINTS)")
    return _cloud_view(db.set_cpu(name, body["cpu"]))


# ---------------- job ----------------

@app.post("/jobs", status_code=201)
def create_job(body: dict, request: Request):
    _check_key(request)
    kind = body.get("kind")
    if kind not in KINDS:
        raise HTTPException(400, f"kind harus salah satu dari {', '.join(KINDS)}")
    params = body.get("params") or {}
    if not isinstance(params, dict):
        raise HTTPException(400, "params harus objek JSON")
    if not body.get("material_path"):
        raise HTTPException(400, "material_path wajib")
    material = media.resolve_material(body["material_path"])
    media.validate(material, kind)
    if kind == "bundle" and not params.get("command"):
        raise HTTPException(400, "params.command wajib untuk job bundle")
    jid = _new(_caller(request, body.get("app")), kind, params, material,
               label=body.get("label"), batch_id=_batch_id(request, params))
    return {"id": jid, "status": "queued"}


@app.post("/jobs/bundle", status_code=201)
async def create_bundle_job(request: Request):
    """Multipart: file (.tar.gz project), command, outputs (pola glob, dipisah
    koma), label, workdir, timeout_s, env (JSON). Header x-app = nama project."""
    _check_key(request)
    form = await request.form()
    upload = form.get("file")
    command = form.get("command")
    if upload is None or not command:
        raise HTTPException(400, "field file dan command wajib")
    params = {"command": command,
              "outputs": [o.strip() for o in (form.get("outputs") or "out/**/*").split(",")
                          if o.strip()]}
    if form.get("workdir"):
        params["workdir"] = form.get("workdir")
    if form.get("timeout_s"):
        params["timeout_s"] = float(form.get("timeout_s"))
    if form.get("env"):
        try:
            params["env"] = json.loads(form.get("env"))
        except ValueError:
            raise HTTPException(400, "env harus JSON objek")
    jid = db.new_id()
    dest = config.JOBS_DIR / jid / (Path(upload.filename or "bundle.tar.gz").name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as f:
        while chunk := await upload.read(1 << 20):
            f.write(chunk)
    _new(_caller(request, form.get("app")), "bundle", params, dest,
         label=form.get("label"), jid=jid)
    return {"id": jid, "status": "queued"}


@app.post("/jobs/external", status_code=201)
def record_external_job(body: dict, request: Request):
    """Catat job RunPod yang dikirim langsung dari luar (scripts/runpod_job.py, GitHub Actions)
    supaya biaya, waktu tunggu, waktu kerja dan periode down ikut tampil di dashboard."""
    _check_key(request)
    try:
        rec = {"app": _app_name(str(body["app"])), "runpod_id": str(body["runpod_id"])[:80],
               "status": str(body["status"]), "submitted_at": float(body["submitted_at"])}
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "wajib: app, runpod_id, status, submitted_at")
    if rec["status"] not in db.EXTERNAL_STATUS:
        raise HTTPException(400, f"status harus salah satu dari {', '.join(db.EXTERNAL_STATUS)}")
    for k in ("delay_s", "exec_s", "cost_usd", "finished_at"):
        if body.get(k) is not None:
            try:
                rec[k] = float(body[k])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{k} harus angka")
    for k in ("label", "gpu", "error", "kind"):
        if body.get(k) is not None:
            rec[k] = str(body[k])[:3000 if k == "error" else 120]
    rec["nvenc"] = body.get("nvenc")
    rec["outputs"] = [str(o)[:200] for o in (body.get("outputs") or [])][:50]
    jid, new = db.record_external(rec)
    return {"id": jid, "new": new}


def _job_or_404(job_id):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job tidak ditemukan")
    return job


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    return db.job_view(_job_or_404(job_id))


@app.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request):
    job = _job_or_404(job_id)
    app_name = request.headers.get("x-app")
    if app_name and app_name != job["app"]:
        raise HTTPException(403, "job ini milik project lain")
    action = service.request_cancel(job)
    view = db.job_view(db.get_job(job_id))
    view["cancel_action"] = action
    return JSONResponse(status_code=202 if action == "cancelling" else 200, content=view)


@app.post("/jobs/{job_id}/retry", status_code=201)
def retry_job(job_id: str):
    job = _job_or_404(job_id)
    if job["status"] in db.ACTIVE:
        raise HTTPException(409, "job masih berjalan")
    if not job["material_path"] or not Path(job["material_path"]).is_file():
        raise HTTPException(410, "bahan job sudah tidak ada, kirim ulang dari project")
    params = json.loads(job["params_json"] or "{}")
    jid = db.new_id()
    material = job["material_path"]
    if Path(material).is_relative_to(config.JOBS_DIR / job["id"]):
        # bundel milik job lama: tautkan ke folder job baru supaya umur file ikut job baru
        new = config.JOBS_DIR / jid / Path(material).name
        new.parent.mkdir(parents=True, exist_ok=True)
        os.link(material, new)
        material = new
    _new(job["app"], job["kind"], params, material, label=job["label"],
         batch_id=job["batch_id"], jid=jid)
    return {"id": jid, "status": "queued", "retry_of": job_id}


@app.get("/jobs/{job_id}/files/{name}")
def job_file(job_id: str, name: str):
    _job_or_404(job_id)
    p = config.RESULTS_DIR / job_id / Path(name).name
    if not p.is_file():
        raise HTTPException(404, "file tidak ada")
    return FileResponse(str(p), filename=p.name)


# ---------------- tautan sementara untuk worker ----------------

@app.get("/f/{token}")
def download_file(token: str):
    rec = db.resolve_token(token)
    if not rec or rec["purpose"] != "download":
        raise HTTPException(404, "tautan tidak valid atau kedaluwarsa")
    p = Path(rec["path"])
    if not p.is_file():
        raise HTTPException(404, "file sudah tidak ada")
    if config.DOWNLOAD_MODE == "xaccel" and (host := media.to_xaccel(p)):
        return Response(headers={"X-Accel-Redirect": config.XACCEL_PREFIX + host})
    return FileResponse(str(p), filename=p.name)


@app.post("/f/{token}")
async def upload_file(token: str, request: Request):
    rec = db.resolve_token(token)
    if not rec or rec["purpose"] != "upload":
        raise HTTPException(404, "tautan tidak valid atau kedaluwarsa")
    name = Path(request.query_params.get("name", "")).name
    if not name or name.startswith("."):
        raise HTTPException(400, "parameter name wajib")
    dest = Path(rec["path"])
    dest.mkdir(parents=True, exist_ok=True)
    part = dest / (name + ".part")
    size = 0
    with open(part, "wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
            size += len(chunk)
    os.replace(part, dest / name)
    return {"ok": True, "name": name, "bytes": size}


# ---------------- transkripsi sinkron (ytclip) ----------------

@app.post("/v1/audio/transcriptions")
async def transcriptions(request: Request):
    _check_key(request)
    if not config.ASR_ENABLED:
        raise HTTPException(503, "ASR GPU nonaktif (RG_ASR_ENABLED=0)")
    form = await request.form()
    upload = form.get("file")
    if upload is None:
        raise HTTPException(400, "field 'file' wajib")
    raw = await upload.read()
    language = form.get("language")
    model = form.get("model") or "whisper-large-v3-turbo"
    # Pemanggil bisa mengulang POST yang sama; hash file+parameter menempel ke job yang sama.
    key = hashlib.sha256(raw + json.dumps([model, language]).encode()).hexdigest()
    job = db.find_by_dedupe(key)
    if job is None:
        jid = db.new_id()
        dest = config.JOBS_DIR / jid / (Path(upload.filename or "audio.flac").name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        try:
            media.validate(dest, "asr")
        except HTTPException:
            dest.unlink()
            raise
        _new(_caller(request), "asr", {"language": language, "model": model}, dest,
             jid=jid, dedupe_key=key)
        job = db.get_job(jid)
    deadline = time.time() + config.TRANSCRIBE_WAIT_TIMEOUT
    while True:
        job = db.get_job(job["id"])
        if job["status"] == "done":
            return JSONResponse(json.loads(job["result_json"])["transcript"])
        if job["status"] not in db.ACTIVE:
            raise HTTPException(502, f"GPU ASR tidak tersedia: {job['error'] or job['status']}")
        if time.time() > deadline:
            raise HTTPException(502, "GPU ASR melewati batas tunggu; hasil tetap disimpan untuk retry")
        await asyncio.sleep(2)
