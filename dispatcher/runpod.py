"""Klien RunPod REST v2 (jalur yang terbukti di benchmark 2026-12-06) + mock untuk tes.

API key: env RUNPOD_API_KEY lebih dulu (di container: dari env file di luar repo),
fallback aikeys server (nama `runio_api_key`) untuk jalan di host. Nilai TIDAK
pernah ditulis ke log/repo.
"""
import os
import subprocess
import time

import httpx

from . import config

BASE = "https://api.runpod.io/v2"
GQL = "https://api.runpod.io/graphql"


def _api_key():
    key = os.environ.get("RUNPOD_API_KEY")
    if key:
        return key.strip()
    out = subprocess.run(
        [config.AIKEYS_BIN, "get", config.AIKEYS_RUNPOD_NAME],
        capture_output=True, text=True, timeout=15,
    )
    if out.returncode != 0:
        raise RuntimeError("gagal mengambil API key RunPod (env/aikeys)")
    return out.stdout.strip()


class RunPodError(RuntimeError):
    pass


class RestRunPod:
    def __init__(self):
        self._key = _api_key()

    def _req(self, method, path, **kw):
        with httpx.Client(timeout=60) as c:
            r = c.request(method, BASE + path,
                          headers={"Authorization": f"Bearer {self._key}"}, **kw)
        if r.status_code >= 400:
            raise RunPodError(f"RunPod {method} {path} -> {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else {}

    def create_pod(self, name, gpu_id, cloud="COMMUNITY"):
        pub = config.SSH_PUB.read_text().strip()
        body = {
            "name": name,
            "image": config.POD_IMAGE,
            "cloud": cloud,
            "gpu": {"id": gpu_id, "count": 1},
            "disk": config.CONTAINER_DISK_GB,
            "ports": ["22/tcp"],
            "startSsh": True,
            # RUNPOD_API_KEY + RG_POD_MAX_SECONDS diteruskan KHUSUS sesi pod
            # ini agar watchdog di dalam pod bisa men-DELETE pod-nya sendiri
            # saat batas umur 15 menit tercapai (perintah mas 2026-12-06:
            # pod yatim pun harus mati walau dispatcher crash). Pod id dibaca
            # watchdog dari env RUNPOD_POD_ID yang disuntik RunPod secara
            # native. Key tidak pernah ditulis ke log.
            "env": {"PUBLIC_KEY": pub,
                    "RUNPOD_API_KEY": self._key,
                    "RG_POD_MAX_SECONDS": str(config.POD_MAX_SECONDS)},
        }
        data = self._req("POST", "/pods", json=body)
        pod = data.get("pod", data)
        return pod.get("id") or data.get("id")

    def get_pod(self, pod_id):
        data = self._req("GET", f"/pods/{pod_id}")
        return data.get("pod", data)

    def list_pods(self):
        data = self._req("GET", "/pods")
        return data.get("pods", [])

    def terminate(self, pod_id):
        try:
            with httpx.Client(timeout=30) as c:
                c.request("DELETE", BASE + f"/pods/{pod_id}",
                          headers={"Authorization": f"Bearer {self._key}"})
        except Exception:
            pass  # terminate bersifat best-effort; reaper cron jadi pengaman

    def confirm_terminated(self, pod_id, timeout=30, interval=3.0):
        """Tunggu sampai pod BENAR-BENAR hilang dari API (404 / tak terdaftar).

        Akuntansi umur penuh pod (mas 2026-12-06 10:32) diukur sampai
        terminate TERKONFIRMASI, bukan sampai perintah DELETE dikirim.
        True = pod terkonfirmasi tiada; False = timeout (pod mungkin masih
        hidup - reaper 15 menit tetap jadi pengaman)."""
        deadline = time.time() + timeout
        while True:
            try:
                pod = self.get_pod(pod_id)
                if not pod or not pod.get("id"):
                    return True
            except Exception:
                return True  # API menjawab 404/error -> pod sudah tidak ada
            if time.time() >= deadline:
                return False
            time.sleep(interval)

    def balance(self):
        """Saldo via GraphQL `myself` (izin read key ini cukup). None bila gagal."""
        try:
            with httpx.Client(timeout=30) as c:
                r = c.post(GQL, json={"query": "query { myself { clientBalance } }"},
                           headers={"Authorization": f"Bearer {self._key}",
                                    "Content-Type": "application/json"})
            return float(r.json()["data"]["myself"]["clientBalance"])
        except Exception:
            return None


def ssh_endpoint(pod):
    """Ekstrak (host, port, user) SSH dari objek pod v2.

    Bentuk nyata API v2 (terverifikasi dari payload asli 2026-12-06):
    pod["ssh"] = {"direct": {...}|None,
                  "proxy": {"host": "ssh.runpod.io", "port": 22,
                            "username": "<pod>-<akun>",
                            "command": "ssh <user>@ssh.runpod.io"}}
    Jalur proxy selalu tersedia; "direct" dipakai lebih dulu bila ada.
    Bentuk lama runtime.ports (list of dict) tetap didukung secara defensif;
    entri non-dict (mis. string "22/tcp" dari field top-level "ports")
    dilewati, BUKAN meledak — bug itulah yang membunuh setiap pod dalam
    +-1 detik (AttributeError pada .get) sebelum SSH sempat dicoba.
    """
    if not isinstance(pod, dict):
        return None
    ssh = pod.get("ssh") or {}
    if isinstance(ssh, dict):
        for kind in ("direct", "proxy"):
            ep = ssh.get(kind)
            if isinstance(ep, dict):
                host = ep.get("host") or ep.get("ip")
                port = ep.get("port") or ep.get("publicPort")
                if host and port:
                    return host, int(port), ep.get("username") or "root"
            elif isinstance(ep, str) and "@" in ep:
                # bentuk string perintah: "ssh user@host [-p port]"
                import re
                m = re.search(r"(\S+)@(\S+)", ep)
                if m:
                    pm = re.search(r"-p\s+(\d+)", ep)
                    return m.group(2), int(pm.group(1)) if pm else 22, m.group(1)
    runtime = pod.get("runtime") or {}
    ports = runtime.get("ports") if isinstance(runtime, dict) else None
    if not ports:
        ports = pod.get("ports") or []
    if isinstance(ports, dict):
        ports = list(ports.values())
    for entry in ports:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("privatePort")) == "22":
            ip = entry.get("ip") or entry.get("publicIp")
            port = entry.get("publicPort") or entry.get("public_port")
            if ip and port:
                return ip, int(port), "root"
    return None


class MockRunPod:
    """Pod palsu untuk tes: tanpa jaringan, tanpa biaya."""

    def __init__(self):
        self.pods = {}
        self._seq = 0

    def create_pod(self, name, gpu_id, cloud="COMMUNITY"):
        self._seq += 1
        pid = f"mockpod{self._seq}"
        self.pods[pid] = {"id": pid, "name": name, "gpu": gpu_id,
                          "cloud": cloud,
                          "desiredStatus": "RUNNING", "created": time.time()}
        return pid

    def get_pod(self, pod_id):
        return self.pods.get(pod_id, {})

    def list_pods(self):
        return list(self.pods.values())

    def terminate(self, pod_id):
        self.pods.pop(pod_id, None)

    def confirm_terminated(self, pod_id, timeout=30, interval=3.0):
        return pod_id not in self.pods

    def balance(self):
        return 9.99


def make_client():
    if config.RUNPOD_BACKEND == "mock":
        return MockRunPod()
    return RestRunPod()
