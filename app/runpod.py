"""Klien RunPod Serverless (/v2/{endpoint}) + mock untuk tes lokal.

Status RunPod: IN_QUEUE, IN_PROGRESS, COMPLETED, FAILED, CANCELLED, TIMED_OUT.
"""
import threading
import time
import uuid

import httpx

from . import config

API = "https://api.runpod.ai/v2"
GQL = "https://api.runpod.io/graphql"


class RunPodError(RuntimeError):
    pass


class RestRunPod:
    def __init__(self, api_key, endpoint_id):
        if not api_key or not endpoint_id:
            raise RunPodError("RUNPOD_API_KEY dan RG_ENDPOINT_ID wajib diisi")
        self._key = api_key
        self._base = f"{API}/{endpoint_id}"

    def _req(self, method, path, **kw):
        try:
            with httpx.Client(timeout=30) as c:
                r = c.request(method, self._base + path,
                              headers={"Authorization": f"Bearer {self._key}"}, **kw)
        except httpx.HTTPError as e:
            raise RunPodError(f"RunPod {path} tidak terjangkau: {type(e).__name__}")
        if r.status_code in (401, 403):
            raise RunPodError(f"RunPod {method} {path} -> {r.status_code}: RUNPOD_API_KEY tidak punya izin "
                              f"ke endpoint ini (butuh All, atau Restricted dengan endpoint ini Read/Write)")
        if r.status_code >= 400:
            raise RunPodError(f"RunPod {method} {path} -> {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else {}

    def run(self, job_input, execution_timeout_s):
        body = {"input": job_input,
                "policy": {"executionTimeout": int(execution_timeout_s * 1000)}}
        return self._req("POST", "/run", json=body)["id"]

    def status(self, rid):
        return self._req("GET", f"/status/{rid}")

    def cancel(self, rid):
        return self._req("POST", f"/cancel/{rid}")

    def health(self):
        return self._req("GET", "/health")

    def balance(self):
        try:
            with httpx.Client(timeout=15) as c:
                r = c.post(GQL, headers={"Authorization": f"Bearer {self._key}"},
                           json={"query": "query { myself { clientBalance } }"})
            return float(r.json()["data"]["myself"]["clientBalance"])
        except Exception:
            return None


class MockRunPod:
    """Menjalankan handler worker asli di thread lokal, meniru status RunPod.

    Dipakai tes dan mode coba (RG_RUNPOD_BACKEND=mock). GPU palsu bisa diatur
    lewat input params._mock_gpu untuk menguji tampilan fallback."""

    def __init__(self):
        self.jobs = {}
        self._lock = threading.Lock()
        self._busy = threading.Lock()                    # max 1 worker, seperti endpoint

    def run(self, job_input, execution_timeout_s):
        rid = "mock-" + uuid.uuid4().hex[:8]
        st = {"id": rid, "status": "IN_QUEUE", "created": time.time(),
              "timeout": execution_timeout_s}
        with self._lock:
            self.jobs[rid] = st
        threading.Thread(target=self._work, args=(rid, job_input), daemon=True).start()
        return rid

    def _work(self, rid, job_input):
        with self._busy:
            self._work_one(rid, job_input)

    def _work_one(self, rid, job_input):
        import os
        from worker import handler
        st = self.jobs[rid]
        time.sleep(0.2)                                  # "boot"
        if st["status"] == "CANCELLED":
            return
        st.update(status="IN_PROGRESS", started=time.time(),
                  delayTime=int((time.time() - st["created"]) * 1000))
        gpu = (job_input.get("params") or {}).get("_mock_gpu")
        os.environ["RG_FAKE_GPU"] = gpu or "Mock GPU"
        job = {"id": rid, "input": job_input}
        handler.on_progress = lambda payload: st.__setitem__("output", payload)
        try:
            out = handler.handler(job)
        except Exception as e:                           # handler seharusnya tidak raise
            out = {"error": f"{type(e).__name__}: {e}"}
        finally:
            handler.on_progress = None
        if st["status"] == "CANCELLED":
            return
        st["executionTime"] = int((time.time() - st["started"]) * 1000)
        if isinstance(out, dict) and out.get("error"):
            st.update(status="FAILED", error=out["error"], output=out)
        else:
            st.update(status="COMPLETED", output=out)

    def status(self, rid):
        st = self.jobs.get(rid)
        if not st:
            raise RunPodError(f"job {rid} tidak dikenal")
        return dict(st)

    def cancel(self, rid):
        st = self.jobs.get(rid)
        if st and st["status"] in ("IN_QUEUE", "IN_PROGRESS"):
            st["status"] = "CANCELLED"
        return {"id": rid, "status": "CANCELLED"}

    def health(self):
        running = sum(1 for s in self.jobs.values() if s["status"] == "IN_PROGRESS")
        queued = sum(1 for s in self.jobs.values() if s["status"] == "IN_QUEUE")
        return {"workers": {"running": running, "idle": 0},
                "jobs": {"inProgress": running, "inQueue": queued}}

    def balance(self):
        return 9.0


_clients = {}
_mock = None


def client(endpoint_id=None):
    """Klien RunPod untuk satu endpoint (bawaan RG_ENDPOINT_ID)."""
    global _mock
    ep = endpoint_id or config.ENDPOINT_ID
    if config.RUNPOD_BACKEND == "mock":
        if _mock is None:
            _mock = MockRunPod()
        return _mock
    if ep not in _clients:
        _clients[ep] = RestRunPod(config.RUNPOD_API_KEY, ep)
    return _clients[ep]
