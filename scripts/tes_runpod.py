#!/usr/bin/env python3
"""Tes RunPod asli (berbayar, kecil): 1 job pendek sampai selesai + 1 job yang dibatalkan.

Jalankan di server sesudah deploy: RG_API_KEY=... python3 scripts/tes_runpod.py
Batas perintah 90 dtk per job, jadi biaya terburuk di bawah $0.10.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

SERVER = os.environ.get("RENDER_GPU_URL", "http://127.0.0.1:47210")
KEY = os.environ.get("RG_API_KEY", "")
APP = "tes-runpod"


def api(path, method="GET"):
    req = urllib.request.Request(SERVER + path, method=method,
                                 headers={"Authorization": f"Bearer {KEY}", "x-app": APP})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def submit(command, *extra):
    with tempfile.TemporaryDirectory() as empty:
        return subprocess.run([sys.executable, str(Path(__file__).with_name("kirim_job.py")), "--server", SERVER,
                               "--app", APP, "--dir", empty, "--command", command, "--timeout", "90", *extra],
                              check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def wait(jid, done, seconds):
    end = time.time() + seconds
    while True:
        job = api(f"/jobs/{jid}")
        if done(job) or time.time() > end:
            return job
        time.sleep(2)


def main():
    if not KEY:
        sys.exit("isi env RG_API_KEY")
    with tempfile.TemporaryDirectory() as out:
        submit("mkdir out && ffmpeg -v error -f lavfi -i testsrc=d=3:s=640x360 out/tes.mp4",
               "--outputs", "out/*.mp4", "--download", out)
        print("1. job pendek: selesai, file terunduh")

    jid = submit("sleep 60", "--no-wait")
    active = ("queued", "running")
    wait(jid, lambda j: j["status"] not in active or j.get("progress") is not None, 300)
    api(f"/jobs/{jid}/cancel", "POST")
    job = wait(jid, lambda j: j["status"] not in active, 120)
    print(f"2. pembatalan: status {job['status']}, biaya ± ${job.get('cost_usd') or 0:.4f}")
    if job["status"] != "cancelled":
        sys.exit("pembatalan TIDAK terkonfirmasi, cek dashboard RunPod")


if __name__ == "__main__":
    main()
