"""Tes perintah mas 2026-12-06 14:30: ASR harus GAGAL CEPAT.

Latar produksi: dua job ASR ytclip (14:18 & 14:23) menunggu 251-255 dtk
lalu menerima 502, karena pod A4500 yang didapat tidak pernah siap SSH dan
wait_ssh 240 dtk tidak dipotong budget stok biasa. Perbaikannya: job ASR
membawa BATAS KERAS (ASR_STOCK_HARD_SECONDS, bawaan 55 sejak 14:55) sejak job masuk —
pola yang sama dengan batas keras render 120 dtk (13:33). Pod yang masih
boot saat batas lewat DI-TERMINATE terkonfirmasi, job langsung jatuh ke
"fallback: stok" (klien pindah ke Groq/lokal), dan biaya umur pod
gagal-boot TETAP tercatat di ledger job.

Semua tanpa pod sungguhan (client/sesi palsu), tanpa biaya.
"""
import json
import time

from dispatcher import config, db, service


class _StuckSession:
    """Sesi palsu: SSH tidak pernah siap (boot menggantung) — meniru pod
    A4500 produksi 14:18/14:23. wait_ssh menghormati timeout yang diberi
    dispatcher (dipangkas 5 dtk agar tes cepat)."""

    def __init__(self, client, pod_id, gpu, rate):
        self.client, self.pod_id, self.gpu, self.rate = client, pod_id, gpu, rate
        self.started_at = time.time()
        self.ip = "10.7.0.1"
        self.terminated_at = None

    def wait_ssh(self, timeout=None):
        time.sleep(min(timeout or 240, 5))
        raise service.PodError("pod tidak siap SSH dalam batas waktu")

    def terminate(self):
        self.client.terminate(self.pod_id)
        self.terminated_at = time.time()

    def terminate_and_confirm(self, timeout=30):
        self.terminate()
        return self.terminated_at

    def lifetime_s(self):
        return (self.terminated_at or time.time()) - self.started_at


class _ReadySession(_StuckSession):
    """Sesi palsu sehat: SSH langsung siap."""

    def wait_ssh(self, timeout=None):
        return


class _OnePodClient:
    def __init__(self):
        self.terminated = []

    def create_pod(self, name, gpu):
        return "pod-asr-macet"

    def get_pod(self, pod_id):
        return {}

    def terminate(self, pod_id):
        self.terminated.append(pod_id)

    def balance(self):
        return 9.99


def _patch(monkeypatch, client, session_cls):
    monkeypatch.setattr(config, "EXECUTOR", "ssh")
    monkeypatch.setattr(service, "_client", client)
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "PodSession", session_cls)


def test_asr_config_default_55():
    # Perintah mas 14:55: terlihat-klien pun < 60 dtk -> bawaan 55
    # (60 terbukti menghasilkan 63-66 dtk terlihat-klien di produksi).
    assert config.ASR_STOCK_HARD_SECONDS == 55


def test_asr_stuck_pod_fails_fast_and_charges(monkeypatch, tmp_path):
    """Job ASR + pod yang tidak pernah siap SSH: job harus selesai
    fallback dalam ~batas keras (di tes diperkecil ke 1 dtk), pod
    di-terminate, dan biaya umur pod TETAP tercatat — bukan 251 dtk
    dan bukan $0 seperti kejadian produksi."""
    monkeypatch.setattr(config, "ASR_STOCK_HARD_SECONDS", 1)
    client = _OnePodClient()
    _patch(monkeypatch, client, _StuckSession)
    material = tmp_path / "a.flac"
    material.write_bytes(b"audio-asr")
    jid = db.new_job("ytclip", "asr", {}, str(material))
    t0 = time.time()
    service._process(db.get_job(jid))
    elapsed = time.time() - t0
    job = db.get_job(jid)
    assert job["status"] == "fallback"
    assert job["error"].startswith("fallback: stok"), job["error"]
    assert "batas keras asr" in job["error"]
    assert "pod-asr-macet" in client.terminated      # pod macet DI-TERMINATE
    assert job["cost_usd"] > 0                        # biaya TETAP tercatat
    assert job["pod_lifetime_s"] >= 1
    assert 1 <= job["stock_wait_s"] < 60              # gagal pada batasnya
    assert elapsed < 30                               # jauh di bawah 251 dtk
    lines = [json.loads(l) for l in open(config.COST_LOG) if l.strip()]
    entry = [l for l in lines if l["job_id"] == jid][-1]
    assert entry["note"] == "fallback: stok"
    assert entry["cost_usd"] == round(job["cost_usd"], 4)


def test_asr_healthy_pod_still_starts_with_deadline(monkeypatch):
    """Pod sehat tidak terpengaruh batas keras: sesi ASR tetap menyala
    dan dikembalikan normal (bukan fallback)."""
    client = _OnePodClient()
    _patch(monkeypatch, client, _ReadySession)
    job = {"kind": "asr", "created_at": time.time()}
    s = service._start_session(
        job, hard_deadline=(job["created_at"]
                            + config.ASR_STOCK_HARD_SECONDS))
    assert s.pod_id == "pod-asr-macet"
    assert s.stock_wait_s < config.ASR_STOCK_HARD_SECONDS
    assert client.terminated == []
