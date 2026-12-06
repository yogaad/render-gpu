"""Tes validasi media SEBELUM pod dibuat (mas 2026-12-06 11:01).

Yang dikunci:
1. File teks disamarkan jadi .mp3 -> 400 di POST /jobs DAN endpoint
   sinkron, pembuatan pod TIDAK pernah dipanggil, job tidak tercipta.
2. Media asli valid lolos validasi (unit + POST /jobs 201).
3. Berkas rusak / durasi 0 -> 400.
"""
import io

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from dispatcher import db, service, validate
from dispatcher.main import app
from mediautil import audio_bytes, av_bytes


def _job_count():
    with db._lock:
        return db._db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]


class _PodGuard:
    """Pengganti klien RunPod: mencatat setiap upaya pembuatan pod."""

    def __init__(self):
        self.create_calls = 0

    def create_pod(self, *a, **k):
        self.create_calls += 1
        raise AssertionError("pod TIDAK BOLEH dibuat untuk input tak valid")


@pytest.fixture
def pod_guard(monkeypatch):
    guard = _PodGuard()
    monkeypatch.setattr(service, "client", lambda: guard)
    return guard


def test_text_disguised_as_mp3_rejected_no_pod(tmp_path, pod_guard):
    fake = tmp_path / "lagu.mp3"
    fake.write_bytes(b"ini cuma teks biasa, bukan audio sama sekali")
    before = _job_count()
    with TestClient(app) as c:
        r = c.post("/jobs", json={"app": "ytclip", "kind": "asr",
                                  "material_path": str(fake)})
        assert r.status_code == 400, r.text
        # Jalur sinkron: trik yang sama seperti file /etc/hostname dulu.
        files = {"file": ("hostname.mp3", io.BytesIO(b"isi /etc/hostname"),
                          "audio/mpeg")}
        r = c.post("/v1/audio/transcriptions", files=files,
                   data={"model": "whisper-large-v3-turbo"},
                   headers={"x-app": "ytclip"})
        assert r.status_code == 400, r.text
    assert pod_guard.create_calls == 0, "pod tidak boleh dibuat"
    assert _job_count() == before, "job tidak boleh masuk antrean"


def test_valid_media_passes(tmp_path):
    audio = tmp_path / "asli.flac"
    audio.write_bytes(audio_bytes(30))
    info = validate.validate_media(audio, "asr")
    assert info["duration"] > 0 and any(s.startswith("audio:") for s in info["streams"])
    video = tmp_path / "asli.mp4"
    video.write_bytes(av_bytes())
    info = validate.validate_media(video, "render")
    assert info["duration"] > 0 and any(s.startswith("video:") for s in info["streams"])
    # Audio saja TIDAK cukup untuk job render (stream video wajib).
    with pytest.raises(HTTPException) as e:
        validate.validate_media(audio, "render")
    assert e.value.status_code == 400
    with TestClient(app) as c:
        r = c.post("/jobs", json={"app": "ytclip", "kind": "asr",
                                  "material_path": str(audio)})
        assert r.status_code == 201, r.text


def test_corrupt_and_zero_duration_rejected(tmp_path, monkeypatch):
    rusak = tmp_path / "rusak.wav"
    rusak.write_bytes(b"\x00\xff" * 512)
    with TestClient(app) as c:
        r = c.post("/jobs", json={"app": "ytclip", "kind": "asr",
                                  "material_path": str(rusak)})
        assert r.status_code == 400, r.text
    # Durasi 0 / tak terbaca dari ffprobe -> tetap 400 (unit, deterministik).
    monkeypatch.setattr(validate, "_probe", lambda p: {
        "format": {"duration": "0"},
        "streams": [{"codec_type": "audio", "codec_name": "flac"}]})
    with pytest.raises(HTTPException) as e:
        validate.validate_media(rusak, "asr")
    assert e.value.status_code == 400
    monkeypatch.setattr(validate, "_probe", lambda p: {
        "format": {},
        "streams": [{"codec_type": "audio", "codec_name": "flac"}]})
    with pytest.raises(HTTPException) as e:
        validate.validate_media(rusak, "asr")
    assert e.value.status_code == 400
