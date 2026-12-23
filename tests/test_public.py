"""Domain publik rungpu: nginx mengirim X-RG-Public: 1."""
from app import config

PUB = {"x-rg-public": "1"}


def test_dashboard_publik_lihat_saja(http):
    for path in ("/", "/api/dashboard"):
        assert http.get(path, headers=PUB).status_code == 200, path
    for path in ("/docs", "/openapi.json"):
        assert http.get(path, headers=PUB).status_code == 404, path
    # saklar terkunci tanpa login admin
    assert http.post("/projects/x/cloud", json={"cloud": True}, headers=PUB).status_code == 403
    assert http.post("/projects/x/cpu", json={"cpu": False}, headers=PUB).status_code == 403
    # tanpa header (lewat tunnel / 127.0.0.1) tetap jalan
    assert http.post("/projects/x/cloud", json={"cloud": False}).status_code == 200


def test_api_publik_tutup_tanpa_kunci(http, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "")
    assert http.get("/projects/x/cloud", headers=PUB).status_code == 503
    h = http.get("/health", headers=PUB)                 # tanda hidup tetap ada
    assert h.status_code == 200 and h.json()["api_key_set"] is False


def test_api_publik_dengan_kunci(http, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "rahasia")
    assert "spent_today_usd" not in http.get("/health", headers=PUB).json()
    assert http.get("/jobs/xyz", headers=PUB).status_code == 401
    ok = {**PUB, "authorization": "Bearer rahasia"}
    assert "spent_today_usd" in http.get("/health", headers=ok).json()
    r = http.get("/projects/pub-app/cloud", headers=ok)
    assert r.status_code == 200 and r.json()["registered_now"] is True


def test_file_token_tetap_terbuka(http, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "rahasia")
    # token salah: dijawab handler /f/ (bukan 401/503 dari penjaga publik)
    assert http.get("/f/token-palsu", headers=PUB).status_code == 404


def test_health_publik_ringkas(http):
    r = http.get("/health", headers={"x-rg-public": "1"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert "spent_today_usd" not in r.json() and "api_key_set" in r.json()
