"""Server render-gpu asli (uvicorn) + backend RunPod mock yang menjalankan
handler worker di thread lokal. Tanpa RunPod, tanpa biaya."""
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="rg-test-"))
HOSTDATA = TMP / "ytclip"            # tiruan volume project lain
HOSTDATA.mkdir()


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = _free_port()
os.environ.update({
    "RG_DATA_DIR": str(TMP / "data"),
    "RG_RUNPOD_BACKEND": "mock",
    "RG_PORT": str(PORT),
    "RG_PUBLIC_BASE": f"http://127.0.0.1:{PORT}/f",
    "RG_POLL_SECONDS": "0.2",
    "RG_PATH_MAP": f"/hostdata={HOSTDATA}",
    "RG_MAX_IN_FLIGHT": "2",
})
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def base():
    import uvicorn
    from app.main import app
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{PORT}"
    server.should_exit = True


@pytest.fixture
def http(base):
    import httpx
    with httpx.Client(base_url=base, timeout=30) as c:
        yield c


def wait_job(http, jid, until=("done", "failed", "cancelled", "fallback"), timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = http.get(f"/jobs/{jid}").json()
        if j["status"] in until:
            return j
        time.sleep(0.2)
    raise AssertionError(f"job {jid} tidak selesai: {j}")
