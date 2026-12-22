#!/usr/bin/env python3
"""Tes endpoint RunPod langsung, tanpa server render-gpu (cukup Python 3).

Bundel dikirim di dalam request (base64), hasil balik di respons, jadi
batasnya kecil: bundel <= 7 MB, hasil <= 13 MB. Untuk job sungguhan pakai
server + scripts/kirim_job.py.

  RUNPOD_API_KEY=... python3 tes_endpoint.py --endpoint <id> --dir ./project \\
      --command "bash render.sh" --outputs "out/*.mp4" --out ./hasil

--exclude menerima nama folder/file (.git) atau path relatif (fonts/besar.ttf).
"""
import argparse
import base64
import io
import json
import os
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

API = "https://api.runpod.ai/v2"
RATE = float(os.environ.get("RG_GPU_RATE_USD_HR", "0.75"))   # tarif tertinggi; GPU 16 GB lebih murah


def call(method, url, key, body=None):
    req = urllib.request.Request(url, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {key}",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def bundle(src, exclude):
    def keep(ti):
        rel = Path(ti.name)
        if any(x in rel.parts or str(rel).startswith(x.rstrip("/")) for x in exclude if x):
            return None
        return ti
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p in sorted(src.iterdir()):
            tar.add(p, arcname=p.name, filter=keep)
    return buf.getvalue()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--endpoint", default=os.environ.get("RG_ENDPOINT_ID"), required=False)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--command", required=True)
    ap.add_argument("--outputs", default="out/**/*")
    ap.add_argument("--exclude", default=".git,node_modules")
    ap.add_argument("--timeout", type=float, default=3100, help="execution timeout detik")
    ap.add_argument("--out", default="hasil-tes")
    a = ap.parse_args()
    key = os.environ.get("RUNPOD_API_KEY")
    if not key or not a.endpoint:
        sys.exit("isi env RUNPOD_API_KEY dan --endpoint (atau env RG_ENDPOINT_ID)")

    raw = bundle(Path(a.dir).expanduser().resolve(), a.exclude.split(","))
    print(f"bundel {len(raw) / 1e6:.2f} MB", file=sys.stderr)
    if len(raw) > 7 * 1024 * 1024:
        sys.exit("bundel > 7 MB, kecilkan dengan --exclude")
    job_input = {"job_id": "tes", "kind": "bundle", "material_name": "bundle.tar.gz",
                 "material_b64": base64.b64encode(raw).decode(),
                 "params": {"command": a.command,
                            "outputs": [o.strip() for o in a.outputs.split(",") if o.strip()]}}
    base = f"{API}/{a.endpoint}"
    t0 = time.time()
    rid = call("POST", f"{base}/run", key,
               {"input": job_input, "policy": {"executionTimeout": int(a.timeout * 1000)}})["id"]
    print(f"job RunPod {rid} terkirim", file=sys.stderr)
    last = None
    while True:
        st = call("GET", f"{base}/status/{rid}", key)
        out = st.get("output") if isinstance(st.get("output"), dict) else {}
        line = f"{st['status']} {out.get('progress', '')} {out.get('note', '')}".strip()
        if line != last:
            print(f"[{time.time() - t0:5.0f} dtk] {line}", file=sys.stderr)
            last = line
        if st["status"] not in ("IN_QUEUE", "IN_PROGRESS"):
            break
        time.sleep(3)
    delay = (st.get("delayTime") or 0) / 1000
    exe = (st.get("executionTime") or 0) / 1000
    print(f"status {st['status']}, antre+boot {delay:.1f} dtk, kerja {exe:.1f} dtk, "
          f"GPU {out.get('gpu')}, biaya ± ${(exe + 5) * RATE / 3600:.4f}", file=sys.stderr)
    if st["status"] != "COMPLETED" or out.get("error"):
        sys.exit(f"gagal: {out.get('error') or st.get('error')}")
    dest = Path(a.out)
    dest.mkdir(parents=True, exist_ok=True)
    for o in out.get("outputs") or []:
        (dest / o["file"]).write_bytes(base64.b64decode(o["b64"]))
        print(dest / o["file"])
    (dest / "status.json").write_text(json.dumps(
        {k: v for k, v in st.items() if k != "output"} | {"output": {
            k: v for k, v in out.items() if k != "outputs"}}, indent=1))


if __name__ == "__main__":
    main()
