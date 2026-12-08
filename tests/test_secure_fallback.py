"""Tes fallback Secure Cloud (mas 2026-12-06 15:07).

Kebijakan: Secure Cloud adalah jalan TERAKHIR — hanya dicoba sesudah
SEMUA kandidat Community gagal didapat, jenis GPU sama/setara (ASR:
VRAM >= 16 GB; render: hanya model NVENC terverifikasi), harga Secure
<= $0,50/jam, di balik saklar RG_SECURE_FALLBACK_ENABLED (bawaan MATI).
Cap biaya $0,30/job & $0,50/hari tidak berubah (diuji di modul biaya).

Semua tanpa pod sungguhan (katalog/client/sesi palsu), tanpa biaya.
"""
import time

import pytest

from dispatcher import catalog, config, service


FAKE_TYPES = [
    {"id": "NVIDIA RTX A5000", "vram_gb": 24,
     "community_price": 0.16, "secure_price": 0.31},
    {"id": "NVIDIA RTX A4000", "vram_gb": 16,
     "community_price": 0.17, "secure_price": 0.29},
    {"id": "NVIDIA RTX A4500", "vram_gb": 20,
     "community_price": 0.19, "secure_price": 0.55},   # Secure > $0,50
    {"id": "NVIDIA GeForce RTX 4090", "vram_gb": 24,
     "community_price": 0.34, "secure_price": 0.49},   # ASR saja (bukan NVENC terverifikasi)
    {"id": "NVIDIA GeForce RTX 3080", "vram_gb": 10,
     "community_price": 0.17, "secure_price": 0.25},   # VRAM < 16 GB
    {"id": "NVIDIA L4", "vram_gb": 24,
     "community_price": None, "secure_price": None},   # harga tak terbaca
]


def _fake_catalog(monkeypatch):
    monkeypatch.setattr(catalog, "fetch_types",
                        lambda force=False: FAKE_TYPES)


# ---------------- daftar kandidat Secure ----------------

def test_secure_asr_candidates_rules(monkeypatch):
    _fake_catalog(monkeypatch)
    got = catalog.asr_candidates(cloud="SECURE")
    ids = [g for g, _ in got]
    assert "NVIDIA RTX A4000" in ids        # setara, $0,29 <= $0,50
    assert "NVIDIA GeForce RTX 4090" in ids  # ASR tanpa syarat NVENC
    assert "NVIDIA RTX A4500" not in ids     # Secure $0,55 > cap $0,50
    assert "NVIDIA GeForce RTX 3080" not in ids  # VRAM < 16 GB
    assert "NVIDIA L4" not in ids            # harga tak terbaca -> konservatif
    rates = [r for _, r in got]
    assert rates == sorted(rates)            # termurah dulu
    assert all(r <= config.SECURE_MAX_PRICE_USD for r in rates)


def test_secure_render_candidates_verified_only(monkeypatch):
    _fake_catalog(monkeypatch)
    got = catalog.render_candidates(cloud="SECURE")
    ids = [g for g, _ in got]
    assert "NVIDIA GeForce RTX 4090" not in ids  # bukan model terverifikasi
    assert "NVIDIA RTX A4500" not in ids          # terverifikasi tapi > cap
    assert set(ids) == {"NVIDIA RTX A5000", "NVIDIA RTX A4000"}


def test_secure_static_fallback_empty(monkeypatch):
    # Snapshot statis hanya memuat harga Community -> Secure kosong
    # (jangan mengarang harga), Community tetap tersedia.
    monkeypatch.setattr(catalog, "fetch_types", lambda force=False: None)
    assert catalog.asr_candidates(cloud="SECURE") == []
    assert catalog.render_candidates(cloud="SECURE") == []
    assert catalog.asr_candidates() != []


def test_secure_switch_default_off():
    # Aturan tim: saklar perilaku baru bawaan 0.
    assert config.SECURE_FALLBACK_ENABLED is False
    assert config.SECURE_MAX_PRICE_USD == 0.50


# ---------------- urutan buruan di _start_session ----------------

class _ReadySession:
    def __init__(self, client, pod_id, gpu, rate):
        self.client, self.pod_id, self.gpu, self.rate = \
            client, pod_id, gpu, rate
        self.started_at = time.time()
        self.ip = "10.7.0.1"
        self.terminated_at = None

    def wait_ssh(self, timeout=None):
        return

    def terminate(self):
        self.terminated_at = time.time()

    def lifetime_s(self):
        return (self.terminated_at or time.time()) - self.started_at


class _CommunityEmptyClient:
    """Community selalu 400 stok kosong; Secure selalu berhasil."""

    def __init__(self):
        self.calls = []

    def create_pod(self, name, gpu, cloud="COMMUNITY"):
        self.calls.append((gpu, cloud))
        if cloud == "COMMUNITY":
            raise Exception(
                "RunPod POST /pods -> 400: no longer any instances available")
        return "pod-secure-1"

    def get_pod(self, pod_id):
        return {}

    def terminate(self, pod_id):
        pass

    def balance(self):
        return 9.99


def _patch(monkeypatch, client):
    monkeypatch.setattr(config, "EXECUTOR", "ssh")
    monkeypatch.setattr(service, "_client", client)
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "PodSession", _ReadySession)
    _fake_catalog(monkeypatch)


def test_secure_tried_only_after_all_community_fail(monkeypatch):
    monkeypatch.setattr(config, "SECURE_FALLBACK_ENABLED", True)
    client = _CommunityEmptyClient()
    _patch(monkeypatch, client)
    job = {"kind": "asr", "created_at": time.time()}
    s = service._start_session(job)
    assert s.pod_id == "pod-secure-1"
    assert s.cloud == "SECURE"
    clouds = [c for _, c in client.calls]
    # Semua upaya Community mendahului upaya Secure pertama.
    first_secure = clouds.index("SECURE")
    assert first_secure > 0
    assert all(c == "COMMUNITY" for c in clouds[:first_secure])
    # Jumlah upaya Community = seluruh daftar kandidat Community.
    assert first_secure == len(config.candidates_for("asr"))


def test_secure_never_tried_when_switch_off(monkeypatch):
    monkeypatch.setattr(config, "SECURE_FALLBACK_ENABLED", False)
    monkeypatch.setattr(config, "STOCK_BUDGET_SECONDS", 0)
    client = _CommunityEmptyClient()
    _patch(monkeypatch, client)
    job = {"kind": "asr", "created_at": time.time()}
    with pytest.raises(service.PodError):
        service._start_session(job)
    assert all(c == "COMMUNITY" for _, c in client.calls)


class _HangSession:
    """Sesi Community yang wait_ssh-nya selalu gagal (pod menggantung);
    mencatat timeout yang diterimanya. Sesi Secure siap pakai."""
    waits = []

    def __init__(self, client, pod_id, gpu, rate):
        self.client, self.pod_id, self.gpu, self.rate = client, pod_id, gpu, rate
        self.started_at = time.time()
        self.ip = "10.7.0.2"
        self.terminated_at = None

    def wait_ssh(self, timeout=None):
        _HangSession.waits.append((getattr(self, "cloud", "COMMUNITY"), timeout))
        if getattr(self, "cloud", "COMMUNITY") == "SECURE":
            return
        raise Exception("pod tidak siap SSH dalam batas waktu")

    def terminate(self):
        self.terminated_at = time.time()

    def lifetime_s(self):
        return (self.terminated_at or time.time()) - self.started_at


class _HangClient(_CommunityEmptyClient):
    """Community: pod tercipta tapi menggantung; Secure: berhasil."""

    def create_pod(self, name, gpu, cloud="COMMUNITY"):
        self.calls.append((gpu, cloud))
        return "pod-" + cloud.lower() + "-1"


def test_community_wait_ssh_capped_so_secure_is_reached(monkeypatch):
    monkeypatch.setattr(config, "SECURE_FALLBACK_ENABLED", True)
    _HangSession.waits = []
    client = _HangClient()
    _patch(monkeypatch, client)
    monkeypatch.setattr(service, "PodSession", _HangSession)
    job = {"kind": "asr", "created_at": time.time()}
    s = service._start_session(job, hard_deadline=time.time() + 150)
    assert s.cloud == "SECURE"
    assert _HangSession.waits, "wait_ssh Community tidak pernah dipanggil"
    comm_waits = [w for c, w in _HangSession.waits if c == "COMMUNITY"]
    assert comm_waits, "tidak ada wait_ssh Community"
    assert all(w <= config.SECURE_COMMUNITY_SSH_CAP_SECONDS
               for w in comm_waits)
    # Upaya Secure sendiri juga dibatasi (bukti 16:12: RTX 2000 Ada
    # menggantung 152 dtk): buruan harus sempat ke kandidat Secure berikut.
    sec_waits = [w for c, w in _HangSession.waits if c == "SECURE"]
    assert sec_waits, "tidak ada wait_ssh Secure"
    assert all(w <= config.SECURE_SSH_CAP_SECONDS for w in sec_waits)
