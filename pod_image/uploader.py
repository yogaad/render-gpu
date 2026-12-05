#!/usr/bin/env python3
"""Pengunggah hasil pod -> dispatcher: SATU proses per job, RESUME, timeout
eksplisit (keputusan mas, 2026-12-06 — pelajaran dari tes biaya pertama:
unggahan preview 819 MB diulang-ulang proses curl duplikat dan tidak pernah
tuntas).

Sifat:
- Idempoten tingkat proses: flock eksklusif non-blocking per job. Bila
  uploader lain untuk job yang sama sedang jalan, proses ini KELUAR —
  dilarang ada dua pengunggah bersamaan.
- Resume sejati per file: sebelum mengirim, tanya server offset byte yang
  sudah diterima (GET <url>?name=<file>); kirim potongan 8 MB dari offset
  itu (POST + header X-Chunk-Offset/X-File-Size). Kegagalan di tengah ->
  tanya ulang offset -> LANJUTKAN dari sana, di dalam proses yang sama.
- Timeout eksplisit: 30 dtk untuk kueri offset, 120 dtk per potongan.
- Server menamai file final hanya saat ukurannya lengkap; file .part di
  server adalah bukti kemajuan, bukan hasil.

Dipakai pod_worker.py bila job.json memuat "upload_url". Tanpa dependensi
di luar stdlib.
"""
import fcntl
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CHUNK_BYTES = 8 * 1024 * 1024
OFFSET_TIMEOUT_S = 30
CHUNK_TIMEOUT_S = 120
MAX_TRIES = 5


def _request(method, url, data=None, headers=None, timeout=CHUNK_TIMEOUT_S):
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


def server_offset(url, name):
    """Offset byte yang sudah diterima server untuk `name` (+ status lengkap)."""
    q = urllib.parse.urlencode({"name": name})
    _, body = _request("GET", f"{url}?{q}", timeout=OFFSET_TIMEOUT_S)
    return json.loads(body)


def upload_file(url, path):
    """Unggah satu file dengan resume. Mengembalikan jumlah byte file."""
    size = path.stat().st_size
    info = server_offset(url, path.name)
    if info.get("complete"):
        return size
    offset = int(info.get("offset", 0))
    tries = 0
    with open(path, "rb") as f:
        while offset < size:
            f.seek(offset)
            chunk = f.read(min(CHUNK_BYTES, size - offset))
            try:
                _, body = _request(
                    "POST", url, data=chunk,
                    headers={"X-File-Name": path.name,
                             "X-Chunk-Offset": str(offset),
                             "X-File-Size": str(size),
                             "Content-Type": "application/octet-stream"})
                resp = json.loads(body)
                offset = size if resp.get("complete") else int(resp["offset"])
                tries = 0
            except urllib.error.HTTPError as e:
                if e.code == 409:  # offset kita basi — sinkronkan dari server
                    offset = int(json.loads(e.read())["offset"])
                    continue
                tries += 1
                if tries >= MAX_TRIES:
                    raise
                time.sleep(2 * tries)
                offset = int(server_offset(url, path.name).get("offset", offset))
            except Exception:
                tries += 1
                if tries >= MAX_TRIES:
                    raise
                time.sleep(2 * tries)
                # Resume sejati: jangan tebak posisi — tanya server.
                offset = int(server_offset(url, path.name).get("offset", offset))
    return size


def upload_dir(url, outdir, job_id):
    """Unggah semua file di outdir. SATU proses per job (flock)."""
    lock_file = open(f"/tmp/rg-upload-{job_id}.lock", "w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"uploader job {job_id}: proses lain sedang berjalan — keluar "
              f"(dilarang duplikat)", flush=True)
        return {"skipped": True, "bytes": 0, "seconds": 0.0, "MBps": 0.0}
    total = 0
    t0 = time.time()
    for p in sorted(Path(outdir).iterdir()):
        if p.is_file() and not p.name.endswith(".part"):
            total += upload_file(url, p)
    dt = time.time() - t0
    stats = {"bytes": total, "seconds": round(dt, 2),
             "MBps": round(total / 1e6 / max(dt, 0.01), 2)}
    print(f"uploader job {job_id}: {stats}", flush=True)
    return stats


if __name__ == "__main__":
    # Pemakaian mandiri: uploader.py <upload_url> <outdir> <job_id>
    print(upload_dir(sys.argv[1], sys.argv[2], sys.argv[3]))
