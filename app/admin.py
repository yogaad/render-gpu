"""Kunci pengaturan dashboard publik.

Dashboard di domain publik bisa dilihat siapa saja. Aksi pengaturan (saklar render
cloud, batal/ulangi job) butuh password admin RG_ADMIN_PASSWORD. Login memberi cookie
HttpOnly bertanda tangan HMAC. Kunci penanda dibuat acak tiap server nyala, jadi
restart = semua sesi keluar. Salah 5 kali dari satu IP = dikunci 5 menit.
"""
import hashlib
import hmac
import secrets
import threading
import time

from . import config

COOKIE = "rg_admin"
_SECRET = secrets.token_bytes(32)
_fails = {}                     # ip -> [jumlah salah, kunci sampai]
_lock = threading.Lock()


def configured():
    return bool(config.ADMIN_PASSWORD)


def client_ip(request):
    # nginx menimpa X-Real-IP dengan alamat asli; tanpa nginx pakai alamat soket
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "?")


def locked_for(ip, now=None):
    now = time.time() if now is None else now
    with _lock:
        n, until = _fails.get(ip, (0, 0))
        return max(0, int(until - now)) if until else 0


def check_password(ip, password, now=None):
    """-> (ok, pesan). Membandingkan hash dengan waktu konstan."""
    now = time.time() if now is None else now
    with _lock:
        n, until = _fails.get(ip, (0, 0))
        if until and until > now:
            return False, f"Terlalu banyak percobaan. Coba lagi {int(until - now)} detik lagi."
        if until and until <= now:
            n, until = 0, 0
        ok = configured() and hmac.compare_digest(
            hashlib.sha256(str(password).encode()).digest(),
            hashlib.sha256(config.ADMIN_PASSWORD.encode()).digest())
        if ok:
            _fails.pop(ip, None)
            return True, ""
        n += 1
        if len(_fails) > 10000:          # jaga memori: buang catatan yang tidak sedang terkunci
            for k in [k for k, (_, u) in _fails.items() if u <= now]:
                _fails.pop(k, None)
        if n >= config.ADMIN_MAX_TRIES:
            _fails[ip] = (0, now + config.ADMIN_LOCK_S)
            return False, f"Password salah. Pengaturan dikunci {int(config.ADMIN_LOCK_S // 60)} menit."
        _fails[ip] = (n, 0)
        return False, f"Password salah. Sisa {config.ADMIN_MAX_TRIES - n} kali coba."


def make_token(now=None):
    exp = int((time.time() if now is None else now) + config.ADMIN_SESSION_S)
    sig = hmac.new(_SECRET, str(exp).encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def token_ok(token, now=None):
    try:
        exp, sig = str(token).split(".", 1)
        good = hmac.new(_SECRET, exp.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good) and int(exp) > (time.time() if now is None else now)
    except (ValueError, TypeError):
        return False


def is_public(request):
    return request.headers.get("x-rg-public") == "1"


def is_admin(request):
    """Lewat 127.0.0.1/tunnel dianggap admin; lewat domain publik butuh cookie login."""
    if not is_public(request):
        return True
    return configured() and token_ok(request.cookies.get(COOKIE, ""))
