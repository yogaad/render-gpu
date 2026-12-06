"""Tes perubahan dispatcher mas 2026-12-06 13:33:

1. RTX 4080 & 4080 SUPER masuk daftar kandidat render (probe NVENC tetap
   wajib), tetap tunduk batas harga $0,30/jam; RTX 3090 TETAP di luar.
2. Host gagal probe DITANDAI persisten (kv bad_hosts): perburuan berikut
   yang mendarat di host itu melewatinya TANPA probe ulang.
3. BATAS KERAS render 120 dtk sejak job masuk: pod yang masih boot saat
   batas lewat DI-TERMINATE, job jatuh ke "fallback: stok", biaya umur
   pod TETAP tercatat di ledger job. ASR tidak terpengaruh.
Semua tanpa pod sungguhan (client/sesi palsu), tanpa biaya.
"""
import json
import time

import pytest

from dispatcher import catalog, config, db, service


# ---------------- 1. 4080 & 4080 SUPER kandidat render ----------------

def test_render_candidates_static_include_4080_pair(monkeypatch):
    monkeypatch.setattr(catalog, "fetch_types", lambda force=False: None)
    got = catalog.render_candidates()
    ids = [g for g, _ in got]
    assert ids == [g for g, _ in config.GPU_CANDIDATES_ENCODE]
    assert "NVIDIA GeForce RTX 4080" in ids
    assert "NVIDIA GeForce RTX 4080 SUPER" in ids
    assert "NVIDIA GeForce RTX 3090" not in ids   # 3090 tetap dilarang render
    rates = [r for _, r in got]
    assert rates == sorted(rates) and all(r <= 0.30 for r in rates)


def test_render_candidates_4080_still_price_capped(monkeypatch):
    types = [
        {"id": "NVIDIA GeForce RTX 4080", "vram_gb": 16, "community_price": 0.27},
        {"id": "NVIDIA GeForce RTX 4080 SUPER", "vram_gb": 16, "community_price": 0.31},
        {"id": "NVIDIA RTX A5000", "vram_gb": 24, "community_price": 0.16},
    ]
    monkeypatch.setattr(catalog, "fetch_types", lambda force=False: types)
    ids = [g for g, _ in catalog.render_candidates()]
    assert "NVIDIA GeForce RTX 4080" in ids        # $0,27 <= batas -> masuk
    assert "NVIDIA GeForce RTX 4080 SUPER" not in ids  # $0,31 > batas -> keluar


# ---------------- 2. host gagal probe ditandai & dilewati ----------------

class _HostClient:
    """Client palsu: tiap pod punya IP host + hasil probe yang ditentukan."""

    def __init__(self, plan):
        self.plan = plan            # pod_id -> (ip, probe_ok)
        self.created = []
        self.terminated = []
        self.probed = []
        self._n = 0

    def create_pod(self, name, gpu):
        self._n += 1
        pid = f"pod-{self._n}"
        self.created.append((pid, gpu))
        return pid

    def get_pod(self, pod_id):
        return {}

    def terminate(self, pod_id):
        self.terminated.append(pod_id)

    def balance(self):
        return 9.99


class _HostSession:
    def __init__(self, client, pod_id, gpu, rate):
        self.client, self.pod_id, self.gpu, self.rate = client, pod_id, gpu, rate
        self.started_at = time.time()
        self.ip, _ = client.plan[pod_id]
        self.terminated_at = None

    def wait_ssh(self, timeout=None):
        pass

    def probe_nvenc(self):
        self.client.probed.append(self.pod_id)
        return self.client.plan[self.pod_id][1]

    def terminate(self):
        self.client.terminate(self.pod_id)
        self.terminated_at = time.time()

    def terminate_and_confirm(self, timeout=30):
        self.terminate()
        return self.terminated_at

    def lifetime_s(self):
        return (self.terminated_at or time.time()) - self.started_at


def _patch_hosts(monkeypatch, client):
    monkeypatch.setattr(config, "EXECUTOR", "ssh")
    monkeypatch.setattr(service, "_client", client)
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "PodSession", _HostSession)
    monkeypatch.setattr(service.time, "sleep", lambda *_: None)


def test_probe_fail_marks_host_and_next_hunt_skips_it(monkeypatch):
    plan = {
        "pod-1": ("10.9.0.1", False),  # host buruk: probe gagal
        "pod-2": ("10.9.0.2", True),
        "pod-3": ("10.9.0.1", True),   # host buruk lagi (probe akan lulus,
                                       # tapi host tertandai -> jangan dicoba)
        "pod-4": ("10.9.0.3", True),
    }
    client = _HostClient(plan)
    _patch_hosts(monkeypatch, client)
    job = {"kind": "render", "created_at": time.time()}

    s1 = service._start_session(job, dedicated=True)
    assert s1.pod_id == "pod-2"                    # pod-1 gagal probe -> lanjut
    assert "pod-1" in client.terminated
    assert "ip:10.9.0.1" in service._bad_hosts()   # host DITANDAI persisten

    s2 = service._start_session(job, dedicated=True)
    assert s2.pod_id == "pod-4"
    assert "pod-3" in client.terminated            # pod di host tertandai dibuang
    assert "pod-3" not in client.probed            # TANPA probe ulang


# ---------------- 3. batas keras render 120 dtk ----------------

class _SlowSession:
    """Sesi palsu: SSH tidak pernah siap (boot menggantung)."""

    def __init__(self, client, pod_id, gpu, rate):
        self.client, self.pod_id, self.gpu, self.rate = client, pod_id, gpu, rate
        self.started_at = time.time()
        self.ip = "10.8.0.1"
        self.terminated_at = None

    def wait_ssh(self, timeout=None):
        time.sleep(min(timeout or 240, 5))
        raise service.PodError("pod tidak siap SSH dalam batas waktu")

    def probe_nvenc(self):
        return True

    def terminate(self):
        self.client.terminate(self.pod_id)
        self.terminated_at = time.time()

    def terminate_and_confirm(self, timeout=30):
        self.terminate()
        return self.terminated_at

    def lifetime_s(self):
        return (self.terminated_at or time.time()) - self.started_at


class _NeverReadySession(_SlowSession):
    """Sesi palsu: SSH langsung gagal tanpa menunggu."""

    def wait_ssh(self, timeout=None):
        raise service.PodError("pod tidak siap SSH dalam batas waktu")


class _OnePodClient:
    def __init__(self):
        self.terminated = []

    def create_pod(self, name, gpu):
        return "pod-boot-lama"

    def get_pod(self, pod_id):
        return {}

    def terminate(self, pod_id):
        self.terminated.append(pod_id)

    def balance(self):
        return 9.99


def test_render_hard_deadline_terminates_and_charges(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "RENDER_STOCK_HARD_SECONDS", 1)
    client = _OnePodClient()
    monkeypatch.setattr(config, "EXECUTOR", "ssh")
    monkeypatch.setattr(service, "_client", client)
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "PodSession", _SlowSession)
    material = tmp_path / "v.mp4"
    material.write_bytes(b"video-deadline")
    jid = db.new_job("ytclip", "render", {}, str(material))
    service._process(db.get_job(jid))
    job = db.get_job(jid)
    assert job["status"] == "fallback"
    assert job["error"].startswith("fallback: stok"), job["error"]
    assert "pod-boot-lama" in client.terminated      # pod boot DI-TERMINATE
    assert job["cost_usd"] > 0                        # biaya TETAP tercatat
    assert job["pod_lifetime_s"] >= 1
    assert job["stock_wait_s"] >= 1                   # waktu aktual s/d batas
    lines = [json.loads(l) for l in open(config.COST_LOG) if l.strip()]
    entry = [l for l in lines if l["job_id"] == jid][-1]
    assert entry["note"] == "fallback: stok"
    # Log biaya membulatkan 4 desimal (perilaku lama): pod 1 dtk x bash,16/jam
    # memang bash,00004 -> tampil 0,0 di log, tapi baris ledger di atas penuh.
    # Yang dibuktikan di sini: angka log KONSISTEN dengan ledger job.
    assert entry["cost_usd"] == round(job["cost_usd"], 4)


def test_asr_has_no_hard_deadline(monkeypatch):
    """Jalur ASR tidak membawa hard_deadline: error stok ASR tetap error
    stok biasa (bukan _HardDeadlineError) dan tanpa biaya pod."""
    client = _OnePodClient()
    monkeypatch.setattr(config, "EXECUTOR", "ssh")
    monkeypatch.setattr(service, "_client", client)
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "PodSession", _NeverReadySession)
    monkeypatch.setattr(config, "STOCK_BUDGET_SECONDS", 0)
    old_job = {"kind": "asr", "created_at": time.time() - 100000}
    with pytest.raises(service.PodError) as ei:
        service._start_session(old_job, dedicated=True)
    assert "GPU_STOCK_EXHAUSTED" in str(ei.value)
    assert not isinstance(ei.value, service._HardDeadlineError)
    assert getattr(ei.value, "pod_cost_usd", 0.0) == 0.0
