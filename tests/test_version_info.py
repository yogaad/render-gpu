"""Info versi asli-dari-CI di /health (perintah mas 2026-12-06 14:07).

Nilai version/deployed_at/commit_message datang HANYA dari env yang
disuntik deploy.yml saat deploy (git log origin/master -1). Tanpa env CI,
/health wajib mengembalikan null — bukan nilai tulis-tangan.
"""
from fastapi.testclient import TestClient

from dispatcher import config
from dispatcher.main import app


def test_health_version_null_tanpa_env_ci(monkeypatch):
    monkeypatch.setattr(config, "APP_VERSION", None)
    monkeypatch.setattr(config, "APP_COMMIT_MESSAGE", None)
    monkeypatch.setattr(config, "APP_DEPLOYED_AT", None)
    monkeypatch.setattr(config, "APP_COMMIT_URL", None)
    with TestClient(app) as c:
        r = c.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["version"] is None
        assert body["deployed_at"] is None
        assert body["commit_message"] is None
        assert body["commit_url"] is None


def test_health_version_dari_env_ci(monkeypatch):
    monkeypatch.setattr(config, "APP_VERSION", "abc1234")
    monkeypatch.setattr(config, "APP_COMMIT_MESSAGE", "feat: contoh pesan")
    monkeypatch.setattr(config, "APP_DEPLOYED_AT", "2026-12-06T14:07:00+07:00")
    monkeypatch.setattr(config, "APP_COMMIT_URL", "https://github.com/yogaad/render-gpu/commit/abc1234deadbeef")
    with TestClient(app) as c:
        body = c.get("/health").json()
        assert body["version"] == "abc1234"
        assert body["commit_message"] == "feat: contoh pesan"
        assert body["deployed_at"] == "2026-12-06T14:07:00+07:00"
        assert body["commit_url"] == "https://github.com/yogaad/render-gpu/commit/abc1234deadbeef"
