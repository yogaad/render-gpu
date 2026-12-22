"""Kunci pengaturan dashboard publik (RG_ADMIN_PASSWORD)."""
import httpx

from app import admin, config
from conftest import wait_job
from helpers import make_bundle

PUB = {"x-rg-public": "1"}


def _pub(base, ip):
    return httpx.Client(base_url=base, timeout=30, headers={**PUB, "x-real-ip": ip})


def test_status_lokal_admin_publik_tidak(http, base):
    assert http.get("/admin/status").json()["admin"] is True
    with _pub(base, "10.0.0.1") as c:
        st = c.get("/admin/status").json()
        assert st["admin"] is False and st["public"] is True


def test_login_belum_diisi(base, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "")
    with _pub(base, "10.0.0.2") as c:
        assert c.post("/admin/login", json={"password": "x"}).status_code == 503


def test_login_buka_saklar_dan_kunci_lagi(base, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "benar")
    with _pub(base, "10.0.0.3") as c:
        assert c.post("/projects/adm/cloud", json={"cloud": True}).status_code == 403
        r = c.post("/admin/login", json={"password": "salah"})
        assert r.status_code == 401 and "Sisa 4" in r.json()["detail"]
        r = c.post("/admin/login", json={"password": "benar"})
        assert r.status_code == 200 and admin.COOKIE in c.cookies
        assert c.get("/admin/status").json()["admin"] is True
        r = c.post("/projects/adm/cloud", json={"cloud": True})
        assert r.status_code == 200 and r.json()["cloud"] is True
        # asal lain ditolak walau cookie benar
        bad = c.post("/projects/adm/cloud", json={"cloud": False}, headers={"origin": "https://jahat.example"})
        assert bad.status_code == 403
        c.post("/admin/logout")
        assert c.post("/projects/adm/cloud", json={"cloud": False}).status_code == 403


def test_salah_lima_kali_dikunci(base, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "benar")
    with _pub(base, "10.0.0.4") as c:
        for _ in range(5):
            r = c.post("/admin/login", json={"password": "salah"})
        assert r.status_code == 401 and "dikunci" in r.json()["detail"]
        # password benar pun ditolak selama terkunci
        r = c.post("/admin/login", json={"password": "benar"})
        assert r.status_code == 401 and "Coba lagi" in r.json()["detail"]
        assert c.get("/admin/status").json()["locked_s"] > 0
    with _pub(base, "10.0.0.5") as other:            # IP lain tidak ikut terkunci
        assert other.post("/admin/login", json={"password": "benar"}).status_code == 200


def test_token_palsu_dan_kedaluwarsa():
    assert admin.token_ok(admin.make_token())
    assert not admin.token_ok("123.abc")
    assert not admin.token_ok(admin.make_token(now=0))
    assert not admin.token_ok("")


def test_publik_tanpa_tautan_unduh_admin_bisa(http, base, monkeypatch):
    tar = config.DATA_DIR / "adm.tar.gz"
    tar.write_bytes(make_bundle("mkdir out; echo x > out/a.txt"))
    r = http.post("/jobs", headers={"x-app": "adm-dl"},
                  json={"kind": "bundle", "material_path": str(tar), "params": {"command": "bash render.sh"}})
    jid = r.json()["id"]
    wait_job(http, jid)
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "benar")
    monkeypatch.setattr(config, "API_KEY", "rahasia")
    with _pub(base, "10.0.0.6") as c:
        row = next(j for j in c.get("/api/dashboard").json()["jobs"] if j["id"] == jid)
        assert row["outputs"] == []
        assert c.get(f"/jobs/{jid}/files/out__a.txt").status_code == 401
        c.post("/admin/login", json={"password": "benar"})
        row = next(j for j in c.get("/api/dashboard").json()["jobs"] if j["id"] == jid)
        assert row["outputs"] == ["out__a.txt"]
        assert c.get(f"/jobs/{jid}/files/out__a.txt").status_code == 200
