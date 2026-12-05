#!/usr/bin/env python3
"""Pengaman pod yatim — dijalankan cron tiap 15 menit (BUKAN pengatur lifecycle utama).

Lifecycle normal diatur dispatcher (pod langsung terminate saat antrean kosong).
Reaper ini hanya membersihkan pod bernama render-gpu-* yang tidak dikenal antrean
dispatcher (mis. dispatcher crash di tengah sesi).
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dispatcher import db  # noqa: E402
from dispatcher.runpod import make_client  # noqa: E402


def main():
    client = make_client()
    known = {j["pod_id"] for j in db.active_jobs() if j.get("pod_id")}
    session_pod = db.get_kv("session_pod")
    if session_pod:
        known.add(session_pod)
    killed = []
    for pod in client.list_pods():
        name = pod.get("name") or ""
        pid = pod.get("id")
        if name.startswith("render-gpu") and pid not in known:
            client.terminate(pid)
            killed.append(pid)
    if killed:
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} reaper: terminate pod yatim {killed}")


if __name__ == "__main__":
    main()
