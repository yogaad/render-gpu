"""Handler RunPod Serverless render-gpu.

Input job (dikirim server):
  job_id        id job di server
  kind          bundle | render | asr
  params        parameter per jenis job
  material_url  tautan bahan (bundel .tar.gz / video / audio), opsional
  material_name nama file bahan
  upload_url    tautan unggah hasil (POST ?name=<file>)

Output: {"ok": true, "kind", "outputs": [{"file", "bytes"}], "gpu", ...}
atau {"error": "..."} (RunPod menandai job FAILED).
"""
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # ytclip_render, asr

on_progress = None          # dipasang mock lokal; di RunPod pakai progress_update
_gpu = None


def gpu_name():
    global _gpu
    if os.environ.get("RG_FAKE_GPU"):
        return os.environ["RG_FAKE_GPU"]
    if _gpu is None:
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                               capture_output=True, text=True, timeout=10)
            _gpu = r.stdout.strip().splitlines()[0] if r.returncode == 0 else "tidak diketahui"
        except (OSError, IndexError, subprocess.TimeoutExpired):
            _gpu = "tidak diketahui"
    return _gpu


def report(job, frac, note=""):
    payload = {"progress": round(max(0.0, min(1.0, frac)), 3), "note": note[:200]}
    if on_progress:
        on_progress(payload)
        return
    import runpod
    runpod.serverless.progress_update(job, payload)


def download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "render-gpu-worker"})
    with urllib.request.urlopen(req, timeout=300) as resp, open(dest, "wb") as f:
        shutil.copyfileobj(resp, f, 1 << 20)
    return dest


def upload(url, path, name, tries=3):
    target = f"{url}?name={urllib.parse.quote(name)}"
    for attempt in range(1, tries + 1):
        try:
            with open(path, "rb") as f:
                req = urllib.request.Request(
                    target, data=f, method="POST",
                    headers={"Content-Length": str(path.stat().st_size),
                             "Content-Type": "application/octet-stream"})
                with urllib.request.urlopen(req, timeout=600) as resp:
                    resp.read()
            return
        except OSError:
            if attempt == tries:
                raise
            time.sleep(2 * attempt)


# ---------------- bundle: project apa pun (Remotion, HyperFrames, ffmpeg) ----------------

_PROGRESS = re.compile(r"^RG_PROGRESS\s+([0-9.]+)\s*(.*)$")
_REMOTION = re.compile(r"Rendered (\d+)/(\d+)")


def _inside(root, rel):
    p = (root / rel).resolve()
    if p != root.resolve() and root.resolve() not in p.parents:
        raise ValueError(f"path keluar dari folder project: {rel}")
    return p


def run_bundle(job, work, bundle, params):
    command = params.get("command")
    if not command:
        raise ValueError("params.command wajib untuk job bundle")
    proj = work / "project"
    proj.mkdir()
    with tarfile.open(bundle, "r:*") as tar:
        tar.extractall(proj, filter="data")
    cwd = _inside(proj, params.get("workdir") or ".")
    env = {**os.environ, **{str(k): str(v) for k, v in (params.get("env") or {}).items()}}
    report(job, 0.02, "bundel siap, mulai render")
    proc = subprocess.Popen(["bash", "-lc", command], cwd=cwd, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1)
    tail = []
    deadline = time.time() + float(params.get("timeout_s") or 3600)
    for line in proc.stdout:
        line = line.rstrip()
        tail = (tail + [line])[-60:]
        m = _PROGRESS.match(line)
        if m:
            report(job, float(m.group(1)), m.group(2))
        else:
            m = _REMOTION.search(line)
            if m and int(m.group(2)):
                report(job, int(m.group(1)) / int(m.group(2)),
                       f"frame {m.group(1)}/{m.group(2)}")
        if time.time() > deadline:
            proc.kill()
            raise RuntimeError("perintah melewati timeout_s")
    code = proc.wait()
    log = "\n".join(tail)
    if code != 0:
        raise RuntimeError(f"perintah keluar kode {code}\n{log[-1500:]}")
    files = []
    for pattern in params.get("outputs") or ["out/**/*"]:
        if pattern.startswith("/") or ".." in Path(pattern).parts:
            raise ValueError(f"pola outputs tidak boleh absolut atau berisi '..': {pattern}")
        files += [p for p in sorted(cwd.glob(pattern)) if p.is_file()]
    if not files:
        raise RuntimeError(f"perintah selesai tapi tidak ada file hasil yang cocok\n{log[-800:]}")
    seen, outputs = set(), []
    for p in dict.fromkeys(files):
        name = str(p.relative_to(cwd)).replace("/", "__")
        if name in seen:
            continue
        seen.add(name)
        outputs.append((p, name))
    return {"ok": True, "kind": "bundle", "log_tail": log[-1500:]}, outputs


# ---------------- handler ----------------

def handler(job):
    inp = job.get("input") or {}
    kind = inp.get("kind")
    params = inp.get("params") or {}
    work = Path(tempfile.mkdtemp(prefix="rg-"))
    t0 = time.time()
    try:
        material = None
        if inp.get("material_url"):
            report(job, 0.0, "unduh bahan")
            name = Path(inp.get("material_name") or "bahan").name
            material = download(inp["material_url"], work / name)
        if kind == "bundle":
            if material is None:
                raise ValueError("job bundle butuh material_url (bundel .tar.gz)")
            result, outputs = run_bundle(job, work, material, params)
        elif kind == "render":
            from ytclip_render import render
            outdir = work / "out"
            outdir.mkdir()
            result = render(params, material, work, outdir,
                            lambda f, n: report(job, f, n))
            outputs = [(outdir / o["file"], o["file"]) for o in result["outputs"]]
        elif kind == "asr":
            from asr import transcribe
            result, outputs = transcribe(params, material), []
        else:
            raise ValueError(f"kind tidak dikenal: {kind}")
        if outputs:
            if not inp.get("upload_url"):
                raise ValueError("upload_url wajib untuk job yang menghasilkan file")
            report(job, 0.98, "unggah hasil")
            extra = {o["file"]: o for o in result.get("outputs") or []}
            listed = []
            for path, name in outputs:
                upload(inp["upload_url"], path, name)
                listed.append({**extra.get(name, {}), "file": name,
                               "bytes": path.stat().st_size})
            result["outputs"] = listed
        result["gpu"] = gpu_name()
        result["work_s"] = round(time.time() - t0, 2)
        return result
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"[:3000], "gpu": gpu_name()}
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    import runpod
    runpod.serverless.start({"handler": handler})
