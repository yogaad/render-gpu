"""Worker pod segar dari repo (insiden overlay 2026-12-07): _pilih_worker
wajib scp worker repo walau /opt/worker ada di pod; /opt/worker hanya
cadangan bila scp gagal; gagal total bila keduanya tidak ada."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dispatcher.pod import PodError, _pilih_worker


class _R:
    def __init__(self, stdout=""):
        self.stdout = stdout


class FakeSession:
    def __init__(self, scp_gagal=False, opt_ada=True):
        self.scp_gagal = scp_gagal
        self.opt_ada = opt_ada
        self.scp_calls = []
        self.ssh_calls = []

    def scp_to(self, local, remote):
        self.scp_calls.append((str(local), remote))
        if self.scp_gagal:
            raise PodError("scp upload gagal (simulasi)")

    def ssh(self, cmd, timeout=120, check=True):
        self.ssh_calls.append(cmd)
        return _R("ada" if self.opt_ada else "tidak")


def test_worker_segar_dipakai_walau_opt_ada():
    s = FakeSession(scp_gagal=False, opt_ada=True)
    assert _pilih_worker(s) == "/root/pod_worker.py"
    assert any(r == "/root/pod_worker.py" for _, r in s.scp_calls)
    assert any(r == "/root/uploader.py" for _, r in s.scp_calls)


def test_fallback_opt_bila_scp_gagal():
    s = FakeSession(scp_gagal=True, opt_ada=True)
    assert _pilih_worker(s) == "/opt/worker/pod_worker.py"


def test_gagal_bila_scp_gagal_dan_opt_tidak_ada():
    s = FakeSession(scp_gagal=True, opt_ada=False)
    try:
        _pilih_worker(s)
    except PodError:
        return
    raise AssertionError("seharusnya PodError")
