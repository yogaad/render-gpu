#!/usr/bin/env python3
"""Kirim satu job langsung ke endpoint RunPod (tanpa server render-gpu) dan catat lognya.

Dipakai GitHub Actions atau mesin mana pun yang punya RUNPOD_API_KEY. Cuma butuh Python 3.
Bundel ikut di dalam request (base64), jadi bundel maks 7 MB dan hasil maks 13 MB.
Untuk bahan besar (rekaman video) pakai server render-gpu + scripts/kirim_job.py.

  RUNPOD_API_KEY=... python3 runpod_job.py --endpoint <id> --app story-ai --label part2 \\
      --dir ./project --command "bash render.sh" --outputs "out/*.mp4" --out ./hasil

Setiap job menulis satu catatan ke --log (JSON lines): waktu kirim, waktu tunggu
(delayTime), waktu kerja (executionTime), GPU, NVENC atau libx264, biaya, status, error.
Kalau RENDER_GPU_URL dan RG_API_KEY diisi, catatan juga dikirim ke dashboard
(POST /jobs/external). Yang gagal terkirim ditandai "sent": false dan bisa dikirim ulang:

  RENDER_GPU_URL=... RG_API_KEY=... python3 runpod_job.py --resend runpod-log.jsonl

--cloud-check: tanya saklar render cloud project ke server dulu. Saklar mati atau
server tidak bisa dihubungi -> tidak kirim ke RunPod, keluar dengan kode 3.
"""
import argparse
import base64
import io
import json
import os
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.runpod.ai/v2"
DEFAULT_RATES = ("RTX 4090=1.34,A40=1.22,RTX A6000=1.22,RTX 3090=0.75,L4=0.75,RTX A5000=0.75,"
                 "RTX 4000 Ada=0.58,RTX A4500=0.58,RTX A4000=0.58")
MAX_RATE = float(os.environ.get("RG_GPU_RATE_USD_HR", "1.34"))
IDLE_S = float(os.environ.get("RG_IDLE_TIMEOUT_S", "5"))
EXIT_SKIPPED = 3


def rates():
    out = {}
    for item in os.environ.get("RG_GPU_RATES", DEFAULT_RATES).split(","):
        if "=" in item:
            name, rate = item.split("=", 1)
            out[name.strip().lower()] = float(rate)
    return out


def rate_for(gpu):
    g = (gpu or "").lower()
    hits = [n for n in rates() if n in g]
    return rates()[max(hits, key=len)] if hits else MAX_RATE


def cost_of(exec_s, gpu):
    """Biaya = (waktu kerja + idle) x tarif GPU yang dipakai. Sama dengan app/service.py."""
    return round((exec_s + IDLE_S) * rate_for(gpu) / 3600, 5) if exec_s else 0.0


def call(method, url, headers, body=None, timeout=120):
    req = urllib.request.Request(url, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={**headers, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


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


def server():
    url = os.environ.get("RENDER_GPU_URL", "").rstrip("/")
    key = os.environ.get("RG_API_KEY") or os.environ.get("RENDER_GPU_KEY")
    return (url, {"Authorization": f"Bearer {key}"}) if url and key else (None, None)


def cloud_on(app):
    """True/False dari saklar dashboard; None kalau server tidak bisa dihubungi."""
    url, hdr = server()
    if not url:
        return None
    try:
        return bool(call("GET", f"{url}/projects/{app}/cloud", hdr, timeout=15)["cloud"])
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        print(f"peringatan: saklar render cloud tidak bisa dicek ({e})", file=sys.stderr)
        return None


def report(rec):
    url, hdr = server()
    if not url:
        return False
    body = {k: v for k, v in rec.items() if k not in ("sent", "endpoint", "delay_ms", "exec_ms")}
    try:
        call("POST", f"{url}/jobs/external", hdr, body, timeout=30)
        return True
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"peringatan: log belum masuk dashboard ({e}); kirim ulang nanti dengan --resend",
              file=sys.stderr)
        return False


def write_log(path, rec):
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def resend(path):
    lines = [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]
    sent = 0
    for rec in lines:
        if not rec.get("sent") and report(rec):
            rec["sent"] = True
            sent += 1
    Path(path).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines))
    print(f"{sent} catatan terkirim, {sum(not r.get('sent') for r in lines)} belum", file=sys.stderr)
    return 0 if all(r.get("sent") for r in lines) else 1


def run(a, key):
    hdr = {"Authorization": f"Bearer {key}"}
    raw = bundle(Path(a.dir).expanduser().resolve(), a.exclude.split(","))
    print(f"bundel {len(raw) / 1e6:.2f} MB", file=sys.stderr)
    if len(raw) > 7 * 1024 * 1024:
        sys.exit("bundel > 7 MB, kecilkan dengan --exclude atau pakai server + kirim_job.py")
    job_input = {"job_id": a.label or "job", "kind": "bundle", "material_name": "bundle.tar.gz",
                 "material_b64": base64.b64encode(raw).decode(),
                 "params": {"command": a.command,
                            "outputs": [o.strip() for o in a.outputs.split(",") if o.strip()]}}
    base = f"{API}/{a.endpoint}"
    rec = {"app": a.app, "label": a.label, "kind": "bundle", "endpoint": a.endpoint,
           "submitted_at": round(time.time(), 3), "status": "failed", "runpod_id": None,
           "delay_s": None, "exec_s": None, "gpu": None, "nvenc": None, "cost_usd": 0.0,
           "error": None, "outputs": [], "sent": False}
    st, out = {}, {}
    try:
        rid = call("POST", f"{base}/run", hdr,
                   {"input": job_input, "policy": {"executionTimeout": int(a.timeout * 1000)}})["id"]
        rec["runpod_id"] = rid
        print(f"job RunPod {rid} terkirim", file=sys.stderr)
        last = None
        while True:
            st = call("GET", f"{base}/status/{rid}", hdr)
            out = st.get("output") if isinstance(st.get("output"), dict) else {}
            waited = time.time() - rec["submitted_at"]
            line = f"{st['status']} {out.get('progress', '')} {out.get('note', '')}".strip()
            if line != last:
                print(f"[{waited:5.0f} dtk] {line}", file=sys.stderr)
                last = line
            if st["status"] == "IN_QUEUE" and waited > a.max_queue:
                call("POST", f"{base}/cancel/{rid}", hdr)
                rec.update(status="timeout",
                           error=f"antre {waited:.0f} dtk tanpa dapat GPU, job dibatalkan")
                rec["delay_s"] = round(waited, 1)
                break
            if st["status"] not in ("IN_QUEUE", "IN_PROGRESS"):
                break
            time.sleep(3)
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        rec["error"] = f"panggilan RunPod gagal: {e}"
    if st.get("status") and rec["status"] != "timeout":
        rec["delay_s"] = round((st.get("delayTime") or 0) / 1000, 1)
        rec["exec_s"] = round((st.get("executionTime") or 0) / 1000, 1)
        rec["gpu"] = out.get("gpu")
        rec["nvenc"] = out.get("nvenc")
        rec["cost_usd"] = cost_of(rec["exec_s"], rec["gpu"])
        ok = st["status"] == "COMPLETED" and not out.get("error")
        rec["status"] = "done" if ok else ("cancelled" if st["status"] == "CANCELLED" else "failed")
        if not ok:
            rec["error"] = str(out.get("error") or st.get("error") or st["status"])[:3000]
    rec["finished_at"] = round(time.time(), 3)
    if rec["status"] == "done":
        dest = Path(a.out)
        dest.mkdir(parents=True, exist_ok=True)
        for o in out.get("outputs") or []:
            (dest / o["file"]).write_bytes(base64.b64decode(o["b64"]))
            rec["outputs"].append(o["file"])
            print(dest / o["file"])
    if rec["runpod_id"]:
        rec["sent"] = report(rec)
    write_log(a.log, rec)
    print(f"status {rec['status']}, tunggu {rec['delay_s']} dtk, kerja {rec['exec_s']} dtk, "
          f"GPU {rec['gpu']}, {'NVENC' if rec['nvenc'] else 'libx264'}, "
          f"biaya ${rec['cost_usd']:.4f}", file=sys.stderr)
    if rec["status"] != "done":
        print(f"gagal: {rec['error']}", file=sys.stderr)
        return 1
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--endpoint", default=os.environ.get("RG_ENDPOINT_ID"))
    ap.add_argument("--app", default=os.environ.get("RG_APP", "lokal"))
    ap.add_argument("--label")
    ap.add_argument("--dir")
    ap.add_argument("--command")
    ap.add_argument("--outputs", default="out/**/*")
    ap.add_argument("--exclude", default=".git,node_modules")
    ap.add_argument("--timeout", type=float, default=1338, help="batas waktu kerja worker (detik)")
    ap.add_argument("--max-queue", type=float, default=1800, help="batas antre sebelum dibatalkan (detik)")
    ap.add_argument("--out", default="hasil")
    ap.add_argument("--log", default="runpod-log.jsonl")
    ap.add_argument("--cloud-check", action="store_true")
    ap.add_argument("--resend", metavar="LOG")
    a = ap.parse_args()
    if a.resend:
        return resend(a.resend)
    if a.cloud_check and cloud_on(a.app) is not True:
        print(f"render cloud {a.app} mati atau server tidak terhubung: tidak kirim ke RunPod",
              file=sys.stderr)
        return EXIT_SKIPPED
    key = os.environ.get("RUNPOD_API_KEY")
    if not key or not a.endpoint or not a.dir or not a.command:
        sys.exit("isi env RUNPOD_API_KEY, --endpoint (atau RG_ENDPOINT_ID), --dir dan --command")
    return run(a, key)


if __name__ == "__main__":
    sys.exit(main())
