"""Domain publik rungpu: nginx mengirim X-RG-Public: 1."""
from app import config

PUB = {"x-rg-public": "1"}


def test_dashboard_ditutup_di_publik(http):
    for path in ("/", "/api/dashboard", "/docs", "/openapi.json"):
        assert http.get(path, headers=PUB).status_code == 404, path
    assert http.post("/projects/x/cloud", json={"cloud": True}, headers=PUB).status_code == 404
    # tanpa header (lewat tunnel / 127.0.0.1) tetap jalan
    assert http.get("/api/dashboard").status_code == 200


def test_api_publik_tutup_tanpa_kunci(http, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "")
    assert http.get("/projects/x/cloud", headers=PUB).status_code == 503
    assert http.get("/health", headers=PUB).status_code == 503


def test_api_publik_dengan_kunci(http, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "rahasia")
    assert http.get("/health", headers=PUB).status_code == 401
    ok = {**PUB, "authorization": "Bearer rahasia"}
    assert http.get("/health", headers=ok).status_code == 200
    r = http.get("/projects/pub-app/cloud", headers=ok)
    assert r.status_code == 200 and r.json()["cloud"] is False


def test_file_token_tetap_terbuka(http, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "rahasia")
    # token salah: dijawab handler /f/ (bukan 401/503 dari penjaga publik)
    assert http.get("/f/token-palsu", headers=PUB).status_code == 404
