#!/usr/bin/env python3
"""Kirim satu folder project ke render-gpu, tunggu selesai, unduh hasilnya.

Hanya butuh Python 3 + curl. Contoh (Remotion):

  python3 kirim_job.py --app samurai3d --label ep02 --dir ~/samurai3d \\
      --command "npm ci && npx remotion render src/index.ts Main out/ep02.mp4 --browser-executable=/usr/bin/chromium" \\
      --outputs "out/*.mp4" --download ./hasil

Folder .git dan node_modules tidak ikut dikirim (ubah dengan --exclude).

--cloud-check: tanya saklar render cloud project dulu. Saklar mati atau server tidak
bisa dihubungi -> tidak kirim, keluar dengan kode 3 (project render lokal).
--log: tambah satu baris JSON per job (waktu kirim, tunggu, kerja, GPU, NVENC, biaya, status).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path


def api(server, path, key=None, method="GET"):
    req = urllib.request.Request(server + path, method=method)
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default=os.environ.get("RENDER_GPU_URL", "https://rungpu.imeijistudio.org"),
                    help="alamat render-gpu (bawaan https://rungpu.imeijistudio.org, atau "
                         "http://127.0.0.1:47210 di server/tunnel)")
    ap.add_argument("--key", default=os.environ.get("RG_API_KEY") or os.environ.get("RENDER_GPU_KEY"),
                    help="kunci RG_API_KEY server (env RG_API_KEY)")
    ap.add_argument("--app", required=True, help="nama project (muncul di dashboard)")
    ap.add_argument("--label", help="nama job, mis. ep02")
    ap.add_argument("--dir", required=True, help="folder project yang dikirim")
    ap.add_argument("--command", required=True, help="perintah render di dalam worker")
    ap.add_argument("--outputs", default="out/**/*", help="pola file hasil, pisahkan koma")
    ap.add_argument("--workdir", help="subfolder tempat perintah dijalankan")
    ap.add_argument("--timeout", type=float, help="batas detik perintah")
    ap.add_argument("--exclude", default=".git,node_modules",
                    help="nama folder/file atau path relatif yang tidak dikirim, pisahkan koma")
    ap.add_argument("--download", help="folder tujuan hasil; kosong = tidak diunduh")
    ap.add_argument("--no-wait", action="store_true", help="kirim lalu langsung keluar")
    ap.add_argument("--cloud-check", action="store_true",
                    help="tanya saklar render cloud dulu; mati/tak terhubung -> keluar kode 3")
    ap.add_argument("--log", help="file JSON lines untuk catatan job (mis. runpod-log.jsonl)")
    a = ap.parse_args()

    if a.cloud_check:
        try:
            on = api(a.server, f"/projects/{urllib.parse.quote(a.app)}/cloud", a.key)["cloud"]
        except Exception as e:          # server mati / kunci salah -> render lokal
            print(f"peringatan: saklar render cloud tidak bisa dicek ({e})", file=sys.stderr)
            on = False
        if not on:
            print(f"render cloud {a.app} mati atau server tidak terhubung: tidak kirim",
                  file=sys.stderr)
            sys.exit(3)

    src = Path(a.dir).expanduser().resolve()
    skip = {x.strip() for x in a.exclude.split(",") if x.strip()}
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / f"{src.name}.tar.gz"
        with tarfile.open(bundle, "w:gz") as tar:
            tar.add(src, arcname=".", filter=lambda ti: None if any(
                x in Path(ti.name).parts or str(Path(ti.name)).startswith(x.rstrip("/"))
                for x in skip) else ti)
        print(f"bundel {bundle.stat().st_size / 1e6:.1f} MB, mengirim…", file=sys.stderr)
        cmd = ["curl", "-sS", "--fail-with-body", "-X", "POST", f"{a.server}/jobs/bundle",
               "-H", f"x-app: {a.app}", "-F", f"file=@{bundle}",
               "--form-string", f"command={a.command}", "--form-string", f"outputs={a.outputs}"]
        for field, val in (("label", a.label), ("workdir", a.workdir), ("timeout_s", a.timeout)):
            if val:
                cmd += ["--form-string", f"{field}={val}"]
        if a.key:
            cmd += ["-H", f"Authorization: Bearer {a.key}"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit(f"gagal kirim: {r.stdout or r.stderr}")
    jid = json.loads(r.stdout)["id"]
    print(f"job {jid} masuk antrean, pantau di {a.server}/", file=sys.stderr)
    if a.no_wait:
        print(jid)
        return
    last = None
    while True:
        job = api(a.server, f"/jobs/{jid}", a.key)
        line = f"{job['status']} {round((job.get('progress') or 0) * 100)}% {job.get('progress_note') or ''}"
        if line != last:
            print(line.strip(), file=sys.stderr)
            last = line
        if job["status"] not in ("queued", "running"):
            break
        time.sleep(3)
    if a.log:
        rec = {k: job.get(k) for k in ("id", "app", "label", "status", "runpod_id", "gpu",
                                       "delay_s", "exec_s", "cost_usd", "error",
                                       "created_at", "started_at", "finished_at")}
        rec["nvenc"] = (job.get("result") or {}).get("nvenc")
        rec["outputs"] = [o["file"] for o in (job.get("result") or {}).get("outputs") or []]
        with open(a.log, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if job["status"] != "done":
        sys.exit(f"job {job['status']}: {job.get('error')}")
    print(f"selesai, biaya ± ${job['cost_usd']:.3f}, GPU {job.get('gpu')}", file=sys.stderr)
    if a.download:
        dest = Path(a.download)
        dest.mkdir(parents=True, exist_ok=True)
        for o in job["result"]["outputs"]:
            req = urllib.request.Request(f"{a.server}/jobs/{jid}/files/{urllib.parse.quote(o['file'])}")
            if a.key:
                req.add_header("Authorization", f"Bearer {a.key}")
            with urllib.request.urlopen(req, timeout=600) as r, open(dest / o["file"], "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            print(dest / o["file"])


if __name__ == "__main__":
    main()
