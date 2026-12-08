"""Loop pekerja dispatcher: antrean -> cek biaya -> pod -> proses -> log -> terminate.

Keputusan lifecycle (mas, 2026-12-06): pod langsung diterminasi begitu antrean kosong,
tanpa masa idle. Satu pod memproses beberapa job berurutan selama antrean terisi.
"""
import json
import logging
import shutil
import subprocess
import time
from pathlib import Path

import httpx

from . import config, db, materials
from .pod import MockSession, PodError, PodSession
from .runpod import make_client

log = logging.getLogger("dispatcher.service")

_client = None
_session = None  # PodSession | MockSession | None
_current_job_id = None  # job yang sedang dijalankan _session (untuk endpoint batal)
_current_session = None  # sesi job aktif (khusus render maupun bersama)
_prewarm_req = None  # dict {app, ledger_id, requested_at} | None: permintaan
                     # pre-warm yang belum jadi pod (diproses run_loop)


def client():
    global _client
    if _client is None:
        _client = make_client()
    return _client


def _log_job(job, status, pod_seconds=0, cost=0.0, gpu=None, note=None, transfer=None):
    params = json.loads(job["params_json"] or "{}")
    result = {}
    if job.get("result_json"):
        try:
            result = json.loads(job["result_json"])
        except Exception:
            result = {}
    duration = params.get("duration_s")
    if duration is None and isinstance(result.get("transcript"), dict):
        duration = result["transcript"].get("duration")
    entry = {
        "job_id": job["id"], "app": job["app"], "kind": job["kind"],
        "video_duration_s": duration, "gpu": gpu or job.get("gpu"),
        "pod_seconds": int(pod_seconds), "cost_usd": round(cost, 4),
        "status": status, "note": note,
        # Akuntansi umur penuh pod (mas 2026-12-06 10:32): cost_usd di atas
        # kini berbasis umur penuh; dua kolom ini pendampingnya di log.
        "pod_lifetime_s": job.get("pod_lifetime_s"),
        "balance_delta_usd": job.get("balance_delta_usd"),
        "cost_source": job.get("cost_source"),
        # Waktu tunggu stok job ini (mas 2026-12-06 12:51).
        "stock_wait_s": job.get("stock_wait_s"),
        "cloud": job.get("cloud"),
    }
    # Kecepatan transfer terukur WAJIB tercatat (keputusan mas): gabungan ukur sisi
    # dispatcher (scp) + sisi pod (tarik HTTP, dilaporkan worker di result._transfer).
    t = dict(transfer or {})
    if isinstance(result.get("_transfer"), dict):
        t.update(result["_transfer"])
    if t:
        entry["transfer"] = t
    db.append_cost_log(entry)


def _cleanup_job_files(job):
    """Akhir job: token SELALU dicabut. File bahan hanya dihapus bila benar-benar
    milik dispatcher — dan TIDAK PERNAH disalin selama job berjalan:

    - bahan di volume ytclip (read-only) -> file asli TIDAK PERNAH dihapus;
      yang berakhir hanya referensi path + token job (keputusan mas 2026-12-06);
    - bahan milik dispatcher di JOBS_DIR (unduhan source_url / unggahan ASR)
      -> dihapus beserta folder job-nya;
    - path lokal lain di luar JOBS_DIR -> bukan milik dispatcher, dibiarkan.
    """
    db.delete_job_tokens(job["id"])
    mp = job.get("material_path")
    if not mp:
        return
    p = Path(mp)
    if materials.is_ytclip_source(p):
        log.info("job %s: bahan volume ytclip %s — referensi dicabut, "
                 "file asli TIDAK dihapus", job["id"], p)
        return
    if not materials.dispatcher_may_delete(p):
        return
    try:
        job_dir = p.parent if p.parent.name == job["id"] else None
        if job_dir and job_dir.exists():
            shutil.rmtree(job_dir, ignore_errors=True)
        elif p.exists():
            p.unlink()
    except Exception:
        pass


def _prepare_material(job):
    """Alur resmi: server MENGUNDUH bahan dari params.source_url ke folder job
    sementara SEBELUM pod dinyalakan. Ini unduhan (byte datang dari jaringan),
    bukan penyalinan file lokal — file lokal yang sudah ada (mis. di volume
    ytclip) tidak pernah masuk fungsi ini dan disajikan langsung dari path
    aslinya (lihat dispatcher/materials.py)."""
    params = json.loads(job["params_json"] or "{}")
    url = params.get("source_url")
    if job.get("material_path") or not url:
        return True
    db.update_job(job["id"], status="preparing")
    job_dir = Path(config.JOBS_DIR) / job["id"]
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        if "youtube.com" in url or "youtu.be" in url:
            if job["kind"] == "asr":
                # Model job resmi: pod HANYA menjalankan Whisper -> bahan cukup
                # AUDIO saja (bestaudio). Video utuh TIDAK diunduh untuk ASR.
                cmd = ["yt-dlp", "-f", "bestaudio/best",
                       "-o", str(job_dir / "source.%(ext)s"), url]
            else:
                # Job render dari URL (alur cadangan): unduh video utuh ke folder
                # job. Alur utama render menerima material_path potongan HQ yang
                # sudah disiapkan server (yt-dlp --download-sections).
                cmd = ["yt-dlp", "-k", "-f", "bv*+ba/b", "--merge-output-format", "mp4",
                       "-o", str(job_dir / "source.%(ext)s"), url]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
            files = sorted(job_dir.glob("source.*"))
            if r.returncode != 0 or not files:
                raise RuntimeError(f"yt-dlp gagal: {r.stderr[-200:]}")
            db.update_job(job["id"], material_path=str(files[0]), status="queued")
        else:
            name = url.split("/")[-1].split("?")[0] or "source.bin"
            dest = job_dir / name
            with httpx.Client(timeout=600, follow_redirects=True) as c:
                with c.stream("GET", url) as resp:
                    resp.raise_for_status()
                    with open(dest, "wb") as f:
                        for chunk in resp.iter_bytes(1 << 20):
                            f.write(chunk)
            db.update_job(job["id"], material_path=str(dest), status="queued")
        return True
    except Exception as e:
        db.update_job(job["id"], status="fallback", error=f"unduh bahan gagal: {e}",
                      finished_at=time.time())
        _log_job(db.get_job(job["id"]), "fallback", note="download_failed")
        _cleanup_job_files(job)
        return False


def _job_budget_s(session):
    """Batas waktu pod untuk SATU job (detik): yang lebih kecil antara pagu
    biaya per job dan BATAS UMUR POD 15 menit (keputusan mas 2026-12-06).
    Dispatcher men-terminate paksa pod yang melewati batas ini; watchdog di
    dalam pod adalah lapis kedua untuk pod yatim."""
    cost_budget = config.MAX_JOB_USD / max(session.rate, 0.01) * 3600
    return min(cost_budget, float(config.POD_MAX_SECONDS))


def _job_run_budget_s(session, turn_start):
    """Sisa budget waktu untuk menjalankan job INI di pod yang SUDAH hidup.

    Dua pagu, dihitung dari CREATE pod (akuntansi umur penuh, mas
    2026-12-06 10:32) - bukan dari job mulai:
    - pagu biaya job: detik tarif yang belum dibebankan sesi ini
      (turn_start - billed_through_s sudah terbakar: boot, probe, jeda);
    - pagu umur pod: POD_MAX_SECONDS - umur pod saat job mulai.
    """
    cost_budget_s = config.MAX_JOB_USD / max(session.rate, 0.01) * 3600
    billed = getattr(session, "billed_through_s", 0.0)
    remaining_cost = cost_budget_s - (turn_start - billed)
    remaining_age = float(config.POD_MAX_SECONDS) - turn_start
    return max(0.0, min(remaining_cost, remaining_age))


class _HardDeadlineError(PodError):
    """Batas keras render terlewati (mas 2026-12-06 13:33): pod yang sedang
    boot sudah diterminasi terkonfirmasi di dalam _start_session; atribut
    stock_wait_s / pod_cost_usd / pod_lifetime_s dibaca _fallback_pod_start
    untuk dicatat ke ledger job."""


# ---------------- registry host buruk (probe NVENC) ----------------
# Perluasan jalur gagal-probe yang SUDAH ada di _start_session (pod gagal
# probe diterminasi <60 dtk lalu kandidat berikutnya dicoba): host fisik
# yang gagal kini DITANDAI persisten di kv dispatcher (kunci "bad_hosts",
# JSON {kunci_host: {gpu, at, reason}}) dan perburuan berikutnya yang
# mendarat di host tertandai langsung melewatinya TANPA probe ulang.
_BAD_HOSTS_KV = "bad_hosts"


def _bad_hosts():
    try:
        return json.loads(db.get_kv(_BAD_HOSTS_KV) or "{}")
    except Exception:
        return {}


def _mark_bad_host(key, gpu, reason="probe NVENC gagal"):
    if not key:
        return
    hosts = _bad_hosts()
    hosts[key] = {"gpu": gpu, "at": time.time(), "reason": reason}
    try:
        db.set_kv(_BAD_HOSTS_KV, json.dumps(hosts))
    except Exception:
        pass
    log.warning("host ditandai buruk: %s (%s, %s)", key, gpu, reason)


def _host_key(session, pod_obj=None):
    """Identitas host fisik satu pod: machineId dari objek pod API
    didahulukan; cadangan = IP endpoint SSH LANGSUNG (host Community
    ber-IP publik sendiri). Endpoint proxy ssh.runpod.io dipakai BERSAMA
    semua pod -> TIDAK pernah jadi identitas. None = tak teridentifikasi
    (penandaan dilewati; perilaku lama terminasi + coba lagi berlaku)."""
    if pod_obj:
        mid = pod_obj.get("machineId") or pod_obj.get("machine_id")
        if mid:
            return f"machine:{mid}"
    ip = getattr(session, "ip", None)
    if ip and ip != "ssh.runpod.io":
        return f"ip:{ip}"
    return None


def _start_session(first_job, dedicated=False, stock_budget_s=None,
                   hard_deadline=None):
    """Nyalakan pod mengikuti kebijakan stok GPU mas (2026-12-06 12:51).

    Kandidat per jenis job dari katalog runtime (config.candidates_for):
    render/encode HANYA model NVENC terverifikasi TANPA 3090, ASR semua
    Community VRAM >= 16 GB tanpa syarat NVENC — keduanya Community saja,
    <= $0,30/jam, termurah dulu. Job encode WAJIB lolos probe NVENC nyata;
    host gagal probe diterminasi lalu kandidat berikutnya dicoba (maks 2
    host/GPU). Job ASR murni tidak butuh probe.

    BATAS TUNGGU STOK: berburu stok dibatasi stock_budget_s detik sejak
    upaya create pertama (bawaan config.STOCK_BUDGET_SECONDS = 90 untuk
    job; pre-warm memakai PREWARM_STOCK_BUDGET_SECONDS = 300 lewat
    parameter ini). Upaya yang SEDANG berjalan (pod terlanjur dibuat,
    menunggu SSH/probe) dibiarkan selesai; yang dilarang adalah MEMULAI
    upaya create baru sesudah batas. Lewat batas -> PodError
    GPU_STOCK_EXHAUSTED dengan atribut stock_wait_s (detik berburu s/d
    keputusan fallback) -> job jatuh ke fallback "fallback: stok".
    Sesi yang berhasil membawa atribut stock_wait_s (s/d pod siap pakai).

    hard_deadline (epoch; job render mas 2026-12-06 13:33, job ASR mas
    2026-12-06 14:30): BATAS KERAS total sejak job masuk (created_at +
    RENDER_STOCK_HARD_SECONDS / ASR_STOCK_HARD_SECONDS).
    Pod yang masih boot saat deadline lewat diterminasi terkonfirmasi dan
    biayanya dibawa _HardDeadlineError; host gagal probe ditandai
    persisten (kv bad_hosts) dan dilewati perburuan berikutnya.
    dedicated=True (job render): sesi TIDAK disimpan sebagai sesi bersama —
    pod baru khusus job itu, diterminasi pemanggil setelah job selesai.
    """
    global _session
    needs_encode = first_job["kind"] in config.ENCODE_KINDS
    if stock_budget_s is None:
        stock_budget_s = config.STOCK_BUDGET_SECONDS
    hunt_start = time.time()
    # State batas keras: biaya pod boot yang dibunuh deadline diakumulasi
    # di sini lalu dibawa _HardDeadlineError ke ledger job.
    job_created_at = first_job.get("created_at") or hunt_start
    wasted = {"cost_usd": 0.0, "lifetime_s": 0.0}

    def _deadline_hit():
        return hard_deadline is not None and time.time() >= hard_deadline

    def _raise_deadline(session=None):
        if session is not None:
            try:
                session.terminate_and_confirm()
            except Exception:
                try:
                    session.terminate()
                except Exception:
                    pass
            life = session.lifetime_s()
            wasted["lifetime_s"] += life
            wasted["cost_usd"] += life / 3600.0 * session.rate
        limit_s = int(hard_deadline - job_created_at)
        err = _HardDeadlineError(
            f"GPU_STOCK_EXHAUSTED: batas keras "
            f"{first_job['kind']} {limit_s} dtk sejak job masuk "
            f"terlewati (pod boot diterminasi; biaya "
            f"${wasted['cost_usd']:.4f} tercatat)")
        err.stock_wait_s = time.time() - job_created_at
        err.pod_cost_usd = wasted["cost_usd"]
        err.pod_lifetime_s = wasted["lifetime_s"]
        raise err

    if config.EXECUTOR == "mock":
        s = MockSession(config.GPU_PRIMARY)
        s.stock_wait_s = 0.0
        if not dedicated:
            _session = s
            db.set_kv("session_pod", s.pod_id)
        return s
    attempts = []

    def _hunt_elapsed():
        return time.time() - hunt_start

    # Daftar buruan: SEMUA Community dulu (kebijakan 12:51); Secure Cloud
    # (mas 15:07) hanya ditambahkan di EKOR daftar bila saklarnya nyala —
    # jadi Secure tidak pernah dicoba sebelum sapuan Community gagal,
    # dan urutan/batas stok/batas keras yang ada tidak berubah.
    hunt = [(g, r, "COMMUNITY")
            for g, r in config.candidates_for(first_job["kind"])]
    if config.SECURE_FALLBACK_ENABLED:
        hunt += [(g, r, "SECURE")
                 for g, r in config.candidates_for(first_job["kind"],
                                                   cloud="SECURE")]
    while True:
        if _deadline_hit():
            _raise_deadline()
        for gpu, rate, cloud in hunt:
            probe_fails = 0
            while probe_fails < 2:
                if _deadline_hit():
                    _raise_deadline()
                if _hunt_elapsed() > stock_budget_s:
                    break  # batas tunggu stok: jangan MULAI upaya baru
                pod_id = None
                s = None
                try:
                    try:
                        pod_id = client().create_pod(
                            f"{config.POD_NAME_PREFIX}-{int(time.time())}",
                            gpu, cloud=cloud)
                    except TypeError:
                        # Client lama/palsu tanpa parameter cloud: hanya
                        # sah untuk Community (perilaku bawaan mereka).
                        if cloud != "COMMUNITY":
                            raise
                        pod_id = client().create_pod(
                            f"{config.POD_NAME_PREFIX}-{int(time.time())}",
                            gpu)
                    if not pod_id:
                        raise PodError("create pod tidak mengembalikan id (stok kosong?)")
                    s = PodSession(client(), pod_id, gpu, rate)
                    s.cloud = cloud
                    # Daftarkan pod ke KV SEKARANG (sebelum wait_ssh yang bisa
                    # makan menit saat image ditarik): tanpa ini reaper
                    # 15-menit bisa mengira pod sesi yang sedang start sebagai
                    # pod yatim dan men-terminasinya di tengah jalan.
                    db.set_kv("session_pod", pod_id)
                    pod_obj = {}
                    try:  # tarif aktual dari API menimpa tarif tabel bila tersedia
                        pod_obj = client().get_pod(pod_id) or {}
                        actual = pod_obj.get("costPerHr")
                        if actual:
                            s.rate = float(actual)
                    except Exception:
                        pod_obj = {}
                    hk = _host_key(s, pod_obj)
                    if needs_encode and hk and hk in _bad_hosts():
                        # Host tertandai buruk dari kegagalan probe
                        # sebelumnya: jangan buang waktu boot + probe.
                        s.terminate()
                        attempts.append(
                            f"{gpu}: host {hk} tertandai buruk - dilewati")
                        probe_fails += 1
                        continue
                    # SSH-wait adalah waktu BOOT pod yang sudah didapat,
                    # bukan tunggu stok — tidak dipotong budget stok BIASA.
                    # Batas KERAS render memotongnya: timeout SSH dibatasi
                    # sisa waktu s/d deadline; lewat -> pod diterminasi.
                    ssh_timeout = 240
                    if hard_deadline is not None:
                        ssh_timeout = max(1, int(hard_deadline - time.time()))
                    if config.SECURE_FALLBACK_ENABLED:
                        # Pod yang menggantung tidak boleh membakar seluruh
                        # jendela: Community 45 dtk (agar Secure sempat
                        # dicoba), Secure 60 dtk (agar kandidat Secure
                        # berikutnya sempat dicoba) — bukti lapangan 15:13
                        # (A4500) & 16:12 (RTX 2000 Ada).
                        ssh_timeout = min(
                            ssh_timeout,
                            config.SECURE_COMMUNITY_SSH_CAP_SECONDS
                            if cloud == "COMMUNITY"
                            else config.SECURE_SSH_CAP_SECONDS)
                    try:
                        s.wait_ssh(timeout=ssh_timeout)
                    except Exception:
                        if _deadline_hit():
                            _raise_deadline(s)
                        raise
                    if _deadline_hit():
                        _raise_deadline(s)
                    hk = _host_key(s) or hk
                    if needs_encode and hk and hk in _bad_hosts():
                        s.terminate()
                        attempts.append(
                            f"{gpu}: host {hk} tertandai buruk - dilewati")
                        probe_fails += 1
                        continue
                    if config.POD_BOOTSTRAP:
                        s.bootstrap()
                    if needs_encode:
                        probe_t0 = time.time()
                        if not s.probe_nvenc():
                            s.terminate()
                            _mark_bad_host(hk, gpu)
                            probe_elapsed = time.time() - probe_t0
                            # Keputusan mas 2026-12-06 10:15: pod gagal
                            # probe harus MATI <60 dtk sejak probe mulai;
                            # waktunya dicatat di log dispatcher + attempts.
                            log.warning(
                                "probe NVENC gagal (%s, pod %s): pod "
                                "diterminasi %.1f dtk setelah probe mulai "
                                "(batas %d dtk)", gpu, pod_id, probe_elapsed,
                                config.PROBE_TERMINATE_BUDGET_SECONDS)
                            attempts.append(
                                f"{gpu}: probe NVENC gagal di host "
                                f"(terminasi {probe_elapsed:.0f} dtk)")
                            probe_fails += 1
                            continue
                    if _deadline_hit():
                        # Pod BARU siap tapi terlambat: batas keras tetap
                        # berlaku — terminasi + fallback, biaya tercatat.
                        _raise_deadline(s)
                    s.stock_wait_s = _hunt_elapsed()
                    if first_job.get("id"):
                        db.update_job(first_job["id"], cloud=cloud)
                    if cloud == "SECURE":
                        log.warning(
                            "sesi SECURE dipakai (fallback terakhir): "
                            "%s pod %s tarif $%.2f/jam sesudah Community "
                            "gagal", gpu, pod_id, rate)
                    if not dedicated:
                        _session = s
                        db.set_kv("session_pod", pod_id)
                    return s
                except _HardDeadlineError:
                    raise
                except Exception as e:
                    log.warning("start sesi gagal (%s/%s): %s",
                                gpu, cloud, str(e)[:200])
                    attempts.append(f"{gpu} [{cloud}]: {str(e)[:120]}")
                    if pod_id:
                        try:
                            client().terminate(pod_id)
                        except Exception:
                            pass
                        if s is not None:
                            # Pod sempat hidup lalu gagal (mis. menggantung
                            # di wait_ssh sampai cap): umurnya tetap biaya
                            # dan WAJIB tercatat di ledger job ini.
                            try:
                                life = s.lifetime_s()
                            except Exception:
                                life = 0.0
                            wasted["lifetime_s"] += life
                            wasted["cost_usd"] += life / 3600.0 * rate
                    break  # buat pod gagal (umumnya stok) -> kandidat berikutnya
            if _hunt_elapsed() > stock_budget_s:
                break
        if _hunt_elapsed() > stock_budget_s:
            break
        time.sleep(5)  # putaran berikutnya sampai batas tunggu stok
    err = PodError(f"GPU_STOCK_EXHAUSTED: stok/probe gagal dalam "
                   f"{stock_budget_s} dtk: {attempts[-6:]}")
    err.stock_wait_s = _hunt_elapsed()
    raise err


def _reconcile_session(s):
    """Tutup buku satu sesi pod (akuntansi umur penuh, mas 2026-12-06 10:32).

    Dipanggil SETELAH terminate terkonfirmasi:
    - ekor umur pod (umur penuh - yang sudah dibebankan) dibebankan ke job
      terakhir sesi, supaya JUMLAH cost semua job = tarif x umur penuh pod;
    - saldo API dibaca lagi; selisih dari saldo sebelum pod dibuat
      (balance_before) dibagikan pro-rata ke job-job sesi sebagai
      balance_delta_usd (angka TERUKUR, terpisah dari estimasi tarif).
      Bila saldo belum terposting (selisih tak tersedia), kolom dibiarkan
      NULL - angka penegakan tetap estimasi tarif x umur penuh.
    - satu entri rekonsiliasi ditulis ke cost log.
    """
    lifetime = s.lifetime_s()
    tail = max(0.0, lifetime - s.billed_through_s)
    jobs = []
    for jid in s.served:
        j = db.get_job(jid)
        if j is not None:
            jobs.append(j)
    if jobs and tail > 0:
        last = jobs[-1]
        extra = tail / 3600.0 * s.rate
        db.update_job(last["id"],
                      cost_usd=(last.get("cost_usd") or 0) + extra,
                      pod_lifetime_s=int(lifetime))
        last["cost_usd"] = (last.get("cost_usd") or 0) + extra
        last["pod_lifetime_s"] = int(lifetime)
        s.billed_through_s = lifetime
    bal_after = None
    delta = None
    try:
        bal_after = client().balance()
    except Exception:
        bal_after = None
    if s.balance_before is not None and bal_after is not None:
        delta = s.balance_before - bal_after
        total = sum((j.get("cost_usd") or 0) for j in jobs)
        for j in jobs:
            share = (delta * (j.get("cost_usd") or 0) / total) if total > 0 \
                else (delta / len(jobs) if jobs else 0.0)
            db.update_job(j["id"], balance_delta_usd=round(share, 6))
    # Baris ledger PRE-WARM sesi ini (bila ada): job memakai pod -> consumed
    # (biaya 0, umur pod sudah dibebankan ke job); yatim -> seluruh umur
    # pod dibebankan ke baris ledger agar mengurangi cap harian.
    if getattr(s, "prewarm_ledger_id", None):
        _settle_prewarm_ledger(s, consumed=bool(jobs))
    db.append_cost_log({
        "type": "session", "batch_id": getattr(s, "batch_id", None),
        "job_id": s.pod_id, "app": "dispatcher", "kind": "session",
        "video_duration_s": None, "gpu": s.gpu,
        "pod_seconds": int(lifetime), "pod_lifetime_s": int(lifetime),
        "cost_usd": round(lifetime / 3600.0 * s.rate, 4),
        "balance_before_usd": s.balance_before,
        "balance_after_usd": bal_after,
        "balance_delta_usd": (round(delta, 6) if delta is not None else None),
        "cost_source": "rate_x_lifetime_est",
        "jobs": list(s.served), "terminated_confirmed": bool(s.terminated_confirmed),
        "status": "session_end",
        "note": ("prewarm_orphan" if getattr(s, "is_prewarm", False) and not jobs
                 else "reconcile"),
    })


def _batch_grace_active(s):
    """True bila sesi batch masih harus ditahan: batch-nya masih punya job
    aktif, atau job terakhir batch selesai < grace lalu (jeda antar-gelombang)."""
    bid = getattr(s, "batch_id", None)
    if not bid:
        return False
    if db.batch_has_active(bid, getattr(s, "batch_app", None)):
        return True
    last = getattr(s, "batch_last_done_at", 0) or 0
    return (time.time() - last) < config.SESSION_IDLE_GRACE_SECONDS


def _stop_session():
    global _session
    s = _session
    if s is not None:
        _session = None
        try:
            s.terminate_and_confirm()
            _reconcile_session(s)
        except Exception:
            log.exception("rekonsiliasi sesi pod %s gagal", getattr(s, "pod_id", "?"))
    db.set_kv("session_pod", "")


# ---------------- PRE-WARM (mas, 2026-12-06 11:52) ----------------
# ytclip memanggil POST /prewarm saat user membuka halaman pilih momen:
# satu pod boot LEBIH DULU dan menunggu job, supaya job berikutnya tidak
# membayar waktu boot. Pod pre-warm adalah SESI BERSAMA biasa (queue.db,
# costing umur penuh, watchdog + POD_MAX_SECONDS tetap berlaku) yang
# dibedakan oleh atribut is_prewarm + baris ledger kind="prewarm":
# - job datang -> memakai pod hangat ini (asr lewat jalur sesi bersama;
#   render MENGADOPSI-nya sebagai pod khususnya) — jam anggaran job memang
#   mulai saat pod create, jadi masa tunggu hangat terbawa ke biaya job;
# - tidak ada job dalam PREWARM_IDLE_SECONDS (bawaan 180 dtk sejak pod
#   SIAP) -> pod diterminasi dan SELURUH umur pod dibebankan ke baris
#   ledger prewarm itu (status "expired") sehingga ikut mengurangi cap
#   harian lewat spent_today_usd() — tidak ada pod berbayar tak tercatat.

def _session_prewarm_pending(s):
    """True bila sesi ini pod pre-warm yang BELUM dipakai job apa pun dan
    jendela tunggu hangatnya belum lewat."""
    return (s is not None and getattr(s, "is_prewarm", False)
            and not getattr(s, "served", None)
            and time.time() < getattr(s, "prewarm_deadline", 0.0))


def _settle_prewarm_ledger(s, consumed):
    """Tutup baris ledger prewarm milik sesi s. consumed=True: ada job yang
    memakai pod -> biaya umur pod sudah dibebankan ke job-job itu lewat
    akuntansi biasa, baris ledger berbiaya 0. consumed=False (yatim):
    seluruh umur pod x tarif dibebankan ke baris ini."""
    lid = getattr(s, "prewarm_ledger_id", None)
    if not lid:
        return
    row = db.get_job(lid)
    if row is None or row["status"] != "prewarm":
        return
    lifetime = s.lifetime_s()
    if consumed:
        db.update_job(lid, status="done", finished_at=time.time(),
                      pod_id=s.pod_id, gpu=s.gpu,
                      pod_lifetime_s=int(lifetime), cost_usd=0.0,
                      cost_source="prewarm_consumed")
        db.prewarm_stat_used()
    else:
        db.update_job(lid, status="expired", finished_at=time.time(),
                      pod_id=s.pod_id, gpu=s.gpu,
                      pod_lifetime_s=int(lifetime),
                      cost_usd=lifetime / 3600.0 * s.rate,
                      cost_source="rate_x_lifetime_est",
                      error="prewarm yatim: tidak ada job dalam "
                            f"{config.PREWARM_IDLE_SECONDS} dtk")
        db.prewarm_stat_wasted()
        # COOLDOWN (mas 2026-12-06 12:01): pre-warm terbuang -> jeda
        # minimum sebelum pre-warm berikutnya boleh boot. Persisten di kv
        # agar tetap berlaku walau dispatcher restart.
        db.set_kv("prewarm_cooldown_until",
                  str(time.time() + config.PREWARM_COOLDOWN_SECONDS))
        log.info("prewarm yatim %s: cooldown %d dtk dimulai",
                 s.pod_id, config.PREWARM_COOLDOWN_SECONDS)


def _supersede_prewarm_req(note):
    """Permintaan pre-warm kalah oleh job yang boot pod-nya sendiri (job
    tiba sebelum pod pre-warm sempat dinyalakan): tidak ada pod khusus
    pre-warm yang pernah hidup -> baris ledger ditutup berbiaya 0."""
    global _prewarm_req
    if _prewarm_req is None:
        return
    lid = _prewarm_req.get("ledger_id")
    _prewarm_req = None
    if lid:
        row = db.get_job(lid)
        if row is not None and row["status"] == "prewarm":
            db.update_job(lid, status="done", finished_at=time.time(),
                          cost_usd=0.0, cost_source="prewarm_superseded",
                          error=note)


def _cooldown_remaining_s():
    """Sisa cooldown pre-warm (detik) dari kv persisten; 0 bila tidak ada."""
    raw = db.get_kv("prewarm_cooldown_until")
    if not raw:
        return 0
    try:
        return max(0, int(float(raw) - time.time()))
    except ValueError:
        return 0


def request_prewarm(app_name):
    """Catat permintaan pre-warm (dipanggil endpoint; boot-nya dikerjakan
    run_loop agar manajemen sesi tetap satu utas). Mengembalikan dict
    status untuk respons endpoint."""
    global _prewarm_req
    if _session is not None:
        return {"status": "warm", "existing": True, **_prewarm_view(_session)}
    if _prewarm_req is not None:
        return {"status": "warming", "existing": True,
                "app": _prewarm_req["app"]}
    cd = _cooldown_remaining_s()
    if cd > 0:
        # Cooldown sesudah pre-warm terbuang: TANPA boot, sebut sisa detik.
        return {"status": "cooldown", "cooldown_remaining_s": cd,
                "detail": f"cooldown prewarm: pre-warm sebelumnya terbuang; "
                          f"boot berikutnya boleh dalam {cd} detik"}
    stats = db.prewarm_stats()
    if stats["booted"] >= config.PREWARM_DAILY_MAX:
        return {"status": "refused", "reason": "prewarm_daily_cap",
                "prewarm_booted_today": stats["booted"],
                "prewarm_daily_max": config.PREWARM_DAILY_MAX,
                "detail": f"cap prewarm harian tercapai: {stats['booted']}/"
                          f"{config.PREWARM_DAILY_MAX} hari ini (WIB)"}
    if db.spent_today_usd() >= config.MAX_DAY_USD:
        return {"status": "refused", "reason": "daily_cap",
                "detail": f"batas biaya harian ${config.MAX_DAY_USD} tercapai"}
    lid = db.new_job(app_name, "prewarm",
                     {"prewarm": True, "idle_seconds": config.PREWARM_IDLE_SECONDS},
                     status="prewarm")
    _prewarm_req = {"app": app_name, "ledger_id": lid, "requested_at": time.time()}
    log.info("prewarm diminta oleh %s (ledger %s)", app_name, lid)
    return {"status": "warming", "existing": False, "app": app_name}


def _prewarm_view(s):
    view = {"pod_id": s.pod_id, "gpu": s.gpu,
            "age_s": int(getattr(s, "elapsed_s", 0))}
    if getattr(s, "is_prewarm", False):
        view["app"] = getattr(s, "prewarm_app", None)
        view["idle_expires_in_s"] = max(
            0, int(getattr(s, "prewarm_deadline", 0) - time.time()))
    return view


def prewarm_status():
    view = {"cooldown_remaining_s": _cooldown_remaining_s(),
            "today": db.prewarm_stats(),
            "daily_max": config.PREWARM_DAILY_MAX}
    if _session is not None:
        return {"status": "warm", **_prewarm_view(_session), **view}
    if _prewarm_req is not None:
        return {"status": "warming", "app": _prewarm_req["app"], **view}
    return {"status": "none", **view}


def _start_prewarm_session():
    """Nyalakan pod pre-warm (dipanggil run_loop saat antrean kosong).
    Pod diboot dengan kandidat ENCODE + probe NVENC (pseudo-job render)
    supaya sah dipakai job asr MAUPUN render berikutnya."""
    global _prewarm_req
    req = _prewarm_req
    if req is None:
        return
    lid = req.get("ledger_id")
    if db.prewarm_stats()["booted"] >= config.PREWARM_DAILY_MAX:
        _prewarm_req = None
        if lid:
            db.update_job(lid, status="failed", finished_at=time.time(),
                          error="cap prewarm harian tercapai sebelum boot")
        return
    if db.spent_today_usd() >= config.MAX_DAY_USD:
        _prewarm_req = None
        if lid:
            db.update_job(lid, status="failed", finished_at=time.time(),
                          error="batas biaya harian tercapai sebelum boot prewarm")
        return
    bal = client().balance()
    if bal is not None and bal < 0.05:
        _prewarm_req = None
        if lid:
            db.update_job(lid, status="failed", finished_at=time.time(),
                          error=f"saldo RunPod terlalu rendah (${bal:.2f})")
        return
    try:
        # Pengecualian pre-warm (mas 2026-12-06 12:55): budget tunggu stok
        # TERPISAH 300 dtk (bukan 90 dtk job) — tidak ada user menunggu.
        s = _start_session({"kind": "render"},
                           stock_budget_s=config.PREWARM_STOCK_BUDGET_SECONDS)
    except Exception as e:
        _prewarm_req = None
        if lid:
            if "GPU_STOCK_EXHAUSTED" in str(e):
                # BATAL-STOK: pod tidak pernah ada -> biaya $0, TIDAK
                # dihitung ke cap boot harian (booted hanya naik saat pod
                # benar-benar boot), TIDAK kena cooldown (cooldown hanya
                # untuk pod yang boot lalu terbuang). stock_wait_s tetap
                # tercatat (+-300) agar terlihat di ledger/laporan.
                db.update_job(
                    lid, status="failed", finished_at=time.time(), cost_usd=0.0,
                    stock_wait_s=getattr(e, "stock_wait_s", 0.0),
                    error="stok-batal: pre-warm batal — stok GPU kosong "
                          f"dalam {config.PREWARM_STOCK_BUDGET_SECONDS} dtk; "
                          "tidak dihitung ke cap boot, tanpa cooldown")
            else:
                # Biaya pod boot yang dibunuh batas keras (pola yang sama
                # dengan _fallback_pod_start di jalur job): _start_session
                # menempelkan pod_cost_usd/pod_lifetime_s pada pengecualian
                # saat pod sempat hidup lalu gagal (mis. SSH tak siap).
                # Tanpa ini biaya pod gagal-boot prewarm hilang dari ledger
                # (celah yang sama dengan koreksi manual $0,0253 di jalur ASR).
                pod_cost = float(getattr(e, "pod_cost_usd", 0.0) or 0.0)
                pod_life = float(getattr(e, "pod_lifetime_s", 0.0) or 0.0)
                fields = {}
                if pod_cost > 0:
                    fields = dict(cost_usd=pod_cost,
                                  pod_lifetime_s=int(pod_life),
                                  cost_source="rate_x_lifetime_est")
                db.update_job(lid, status="failed", finished_at=time.time(),
                              stock_wait_s=getattr(e, "stock_wait_s", 0.0),
                              error=f"boot prewarm gagal: {str(e)[:300]}",
                              **fields)
                if pod_cost > 0:
                    _log_job(db.get_job(lid), "failed",
                             pod_seconds=int(pod_life), cost=pod_cost,
                             note="prewarm_boot_failed")
        log.warning("boot prewarm gagal: %s", str(e)[:200])
        return
    s.is_prewarm = True
    s.prewarm_app = req["app"]
    s.prewarm_ledger_id = lid
    s.prewarm_deadline = time.time() + config.PREWARM_IDLE_SECONDS
    db.prewarm_stat_boot()
    if getattr(s, "balance_before", None) is None:
        s.balance_before = bal
    if lid:
        db.update_job(lid, pod_id=s.pod_id, gpu=s.gpu,
                      stock_wait_s=getattr(s, "stock_wait_s", 0.0))
    _prewarm_req = None
    log.info("prewarm: pod %s (%s) hangat, menunggu job s/d %d dtk",
             s.pod_id, s.gpu, config.PREWARM_IDLE_SECONDS)


def _fallback_pod_start(job, e):
    """Job gagal SEBELUM pod menyala. Kehabisan stok dalam batas tunggu
    (mas 2026-12-06 12:51) dicatat persis dengan alasan "fallback: stok"
    (error job + note log biaya) dan stock_wait_s ikut tercatat. Sinyal ke
    klien TIDAK berubah: status job tetap "fallback" — ytclip render
    membaca status itu sebagai pemicu CPU, endpoint ASR sinkron
    menerjemahkannya ke HTTP 502 (ytclip -> Groq, orbquoted -> lokal),
    persis jalur kegagalan boot sebelumnya."""
    if "GPU_STOCK_EXHAUSTED" in str(e):
        note = "fallback: stok"
        error = f"fallback: stok: {e}"
    else:
        note = "pod_start_failed"
        error = str(e)
    # Biaya pod boot yang dibunuh batas keras (render mas 2026-12-06
    # 13:33; ASR 14:30) TETAP dicatat ke job ini: cost_usd +
    # pod_lifetime_s di baris
    # job (ikut terhitung pagar harian) dan di log biaya.
    pod_cost = float(getattr(e, "pod_cost_usd", 0.0) or 0.0)
    pod_life = float(getattr(e, "pod_lifetime_s", 0.0) or 0.0)
    fields = {}
    if pod_cost > 0:
        fields = dict(cost_usd=pod_cost, pod_lifetime_s=int(pod_life),
                      cost_source="rate_x_lifetime_est")
    db.update_job(job["id"], status="fallback", error=error,
                  stock_wait_s=getattr(e, "stock_wait_s", 0.0),
                  finished_at=time.time(), **fields)
    _log_job(db.get_job(job["id"]), "fallback",
             pod_seconds=int(pod_life), cost=pod_cost, note=note)
    _cleanup_job_files(job)


class _JobCancelled(Exception):
    """Diangkat di dalam _process saat job ditandai cancel_requested."""


_JOB_TERMINAL = ("done", "failed", "fallback", "cancelled")


def request_cancel(job):
    """Minta batalkan job (endpoint POST /jobs/{id}/cancel, mas 2026-12-06 19:23).

    - queued    -> langsung 'cancelled' (pod tidak pernah dinyalakan, biaya 0).
    - preparing -> ditandai cancel_requested; run_loop menutupnya sesudah
                   persiapan material, sebelum _process.
    - running   -> ditandai cancel_requested + pod sesi aktif DI-TERMINATE
                   saat itu juga supaya job tidak jadi yatim berbayar;
                   _process menutupnya sebagai 'cancelled' dengan akuntansi
                   umur pod yang sama seperti jalur selesai/gagal.
    - terminal  -> tidak berubah (idempoten).
    """
    status = job["status"]
    if status in _JOB_TERMINAL:
        return {"action": "already_terminal", "job": job}
    if status == "queued":
        db.update_job(job["id"], status="cancelled",
                      error="dibatalkan oleh pemanggil", finished_at=time.time())
        _log_job(job, "cancelled", note="cancel_queued")
        return {"action": "cancelled", "job": db.get_job(job["id"])}
    db.update_job(job["id"], cancel_requested=1)
    if status == "running" and _current_job_id == job["id"]:
        # Pod job render khusus tidak ada di _session global (sesi
        # bersama ASR saja) — terminasi sesi AKTIF job ini supaya pod
        # tidak jalan terus berbayar sesudah batal diminta.
        sess = _current_session if _current_session is not None else _session
        if sess is not None:
            try:
                sess.terminate()
            except Exception:
                log.exception("terminasi pod untuk batal job %s gagal", job["id"])
    return {"action": "cancelling", "job": db.get_job(job["id"])}


def _process(job):
    global _session, _current_job_id, _current_session
    # Pagar biaya harian (akumulasi log/db) — pod TIDAK dinyalakan bila melewati batas.
    if db.spent_today_usd() >= config.MAX_DAY_USD:
        db.update_job(job["id"], status="fallback",
                      error=f"batas biaya harian ${config.MAX_DAY_USD} tercapai",
                      finished_at=time.time())
        _log_job(job, "fallback", note="daily_cap")
        _cleanup_job_files(job)
        return
    bal = client().balance()
    if bal is not None and bal < 0.05:
        db.update_job(job["id"], status="fallback",
                      error=f"saldo RunPod terlalu rendah (${bal:.2f})",
                      finished_at=time.time())
        _log_job(job, "fallback", note="low_balance")
        _cleanup_job_files(job)
        return

    # Job render: pod BARU khusus (dedicated) — KECUALI render ber-batch_id:
    # batch memakai SESI BERSAMA supaya >=3 klip berbagi 1 pod
    # (Rubick, Exort 22:52). Job asr: sesi bersama selama antrean terisi;
    # antrean kosong -> sesi diterminasi run_loop (kecuali grace batch).
    batch_id = job.get("batch_id")
    dedicated = job["kind"] == "render" and not batch_id
    session = None
    job_stock_wait = 0.0  # tunggu stok yang dibayar job INI (pod warisan = 0)
    # Pagar umur sesi bersama: pod yang sudah melewati batas umur 15 menit
    # diterminasi paksa dan diganti pod baru untuk job berikutnya.
    if _session is not None and _session.elapsed_s >= config.POD_MAX_SECONDS:
        log.info("sesi pod %s melewati batas umur %s dtk — terminasi paksa",
                 _session.pod_id, config.POD_MAX_SECONDS)
        _stop_session()
    if dedicated:
        if _session_prewarm_pending(_session):
            # ADOPSI pod pre-warm (mas 2026-12-06 11:52): job render memakai
            # pod hangat TANPA boot baru. Pod ini diboot dengan kandidat
            # encode + probe NVENC, jadi sah untuk render; seluruh umur pod
            # (termasuk masa tunggu hangat) dibebankan ke job ini oleh
            # akuntansi pod khusus di bawah, dan ledger prewarm ditutup
            # sebagai consumed.
            session = _session
            _session = None
            log.info("job %s mengadopsi pod prewarm %s (tanpa boot baru)",
                     job["id"], session.pod_id)
        else:
            if _session is not None:
                _stop_session()
            _supersede_prewarm_req("kalah oleh job render yang boot pod khusus")
            try:
                session = _start_session(
                    job, dedicated=True,
                    hard_deadline=(job["created_at"]
                                   + config.RENDER_STOCK_HARD_SECONDS))
            except PodError as e:
                _fallback_pod_start(job, e)
                return
            job_stock_wait = getattr(session, "stock_wait_s", 0.0)
    else:
        if _session is not None and batch_id and job["kind"] == "render" \
                and not getattr(_session, "nvenc", None):
            # Sesi bersama yang ada diboot untuk ASR (tanpa probe NVENC);
            # render batch wajib pod NVENC terverifikasi -> ganti sesi.
            log.info("sesi %s bukan NVENC-terverifikasi, diganti untuk batch render %s",
                     _session.pod_id, batch_id)
            _stop_session()
        if _session is None:
            try:
                # ASR membawa BATAS KERAS 60 dtk (mas 2026-12-06 14:30):
                # pod diam/error saat boot dibunuh pada batasnya dan job
                # langsung fallback, bukan menunggu wait_ssh 240 dtk.
                _start_session(
                    job,
                    hard_deadline=(job["created_at"]
                                   + (config.RENDER_STOCK_HARD_SECONDS
                                      if job["kind"] == "render"
                                      else config.ASR_STOCK_HARD_SECONDS)))
            except PodError as e:
                _fallback_pod_start(job, e)
                return
            _supersede_prewarm_req("kalah oleh job yang boot pod sendiri")
            job_stock_wait = getattr(_session, "stock_wait_s", 0.0)
        session = _session

    # Saldo yang dibaca di awal _process (SEBELUM _start_session membuat
    # pod) menjadi patokan selisih saldo terukur untuk sesi baru ini.
    if session is not None and getattr(session, "balance_before", None) is None:
        session.balance_before = bal

    db.update_job(job["id"], status="running", pod_id=session.pod_id, gpu=session.gpu)
    if batch_id:
        session.batch_id = batch_id
        session.batch_app = job["app"]
    turn_start = session.elapsed_s
    budget_s = _job_run_budget_s(session, turn_start)
    result, error = None, None
    cancelled = False
    _current_job_id = job["id"]
    _current_session = session
    try:
        fresh = db.get_job(job["id"])
        if fresh and fresh.get("cancel_requested"):
            raise _JobCancelled()
        result = session.run_job(db.get_job(job["id"]), budget_s)
    except _JobCancelled:
        cancelled = True
    except Exception as e:
        fresh = db.get_job(job["id"])
        if fresh and fresh.get("cancel_requested"):
            cancelled = True
        else:
            error = e
    finally:
        _current_job_id = None
        _current_session = None
    if not cancelled and error is None:
        fresh = db.get_job(job["id"])
        if fresh and fresh.get("cancel_requested"):
            cancelled = True
            result = None
    exec_seconds = session.elapsed_s - turn_start

    # AKUNTANSI UMUR PENUH POD (mas 2026-12-06 10:32): cost_usd BUKAN lagi
    # tarif x jendela eksekusi (pod_seconds). Pod khusus (render): SELURUH
    # umur pod (create -> terminate TERKONFIRMASI) dibebankan ke job ini,
    # dan selisih saldo API sebelum/sesudah dicatat sebagai balance_delta_usd
    # job itu. Sesi bersama (asr): job dibebankan irisan umur sejak job
    # sebelumnya selesai; ekor umur + pembagian selisih saldo ditutup oleh
    # _reconcile_session saat sesi berhenti. Angka penegakan cap ($0,30/job,
    # $0,50/hari) = estimasi tarif x umur penuh ini (cost_source), karena
    # selisih saldo RunPod terposting berjeda (temuan trace 2026-12-06).
    bal_after = None
    if dedicated:
        session.terminate_and_confirm()
        lifetime_s = session.lifetime_s()
        billable_s = lifetime_s
        try:
            bal_after = client().balance()
        except Exception:
            bal_after = None
        if getattr(session, "prewarm_ledger_id", None):
            # Pod khusus ini pod pre-warm yang diadopsi: umur penuhnya sudah
            # dibebankan ke job ini -> ledger prewarm consumed (biaya 0).
            _settle_prewarm_ledger(session, consumed=True)
            db.set_kv("session_pod", "")
    else:
        lifetime_s = session.elapsed_s
        billable_s = lifetime_s - session.billed_through_s
        session.billed_through_s = lifetime_s
        session.served.append(job["id"])
        if batch_id:
            session.batch_last_done_at = time.time()
    cost = billable_s / 3600.0 * session.rate
    bdelta = None
    if dedicated and session.balance_before is not None and bal_after is not None:
        bdelta = round(session.balance_before - bal_after, 6)
    fields = dict(cost_usd=cost, pod_seconds=int(exec_seconds),
                  pod_lifetime_s=int(lifetime_s), balance_delta_usd=bdelta,
                  stock_wait_s=job_stock_wait,
                  cost_source="rate_x_lifetime_est", finished_at=time.time())
    if cancelled:
        db.update_job(job["id"], status="cancelled",
                      error="dibatalkan oleh pemanggil", **fields)
        _log_job(db.get_job(job["id"]), "cancelled", exec_seconds, cost,
                 note="cancel_running",
                 transfer=getattr(session, "last_transfer", None))
        if not dedicated:
            _stop_session()  # pod bersama sudah diterminasi; jangan dipakai lagi
    elif error is None:
        db.update_job(job["id"], status="done", result_json=json.dumps(result), **fields)
        _log_job(db.get_job(job["id"]), "success", exec_seconds, cost,
                 transfer=getattr(session, "last_transfer", None))
    else:
        db.update_job(job["id"], status="fallback", error=str(error)[:500], **fields)
        _log_job(db.get_job(job["id"]), "fallback", exec_seconds, cost, note="pod_error",
                 transfer=getattr(session, "last_transfer", None))
        if not dedicated:
            _stop_session()  # pod bersama bermasalah -> jangan dipakai job berikutnya
    _cleanup_job_files(job)


def run_loop():
    db.requeue_stale()
    # Baris ledger prewarm sisa proses sebelumnya (crash/restart): pod-nya
    # ditangani jalur session_pod basi di bawah / reaper; barisnya ditutup
    # agar tidak menggantung berstatus "prewarm" selamanya.
    db.expire_stale_prewarm()
    stale_pod = db.get_kv("session_pod")
    if stale_pod:  # pod sisa sesi sebelumnya (crash) -> terminasi; sisanya urusan reaper
        try:
            client().terminate(stale_pod)
        except Exception:
            pass
        db.set_kv("session_pod", "")
    while True:
        try:
            job = db.next_queued_job()
            if job is None:
                if _session is not None:
                    if _session_prewarm_pending(_session):
                        # Pod pre-warm masih dalam jendela tunggu hangat:
                        # JANGAN diterminasi walau antrean kosong.
                        time.sleep(2)
                        continue
                    if _batch_grace_active(_session):
                        # Batch masih jalan / dalam grace 25 dtk:
                        # tahan pod untuk gelombang berikutnya.
                        time.sleep(2)
                        continue
                    _stop_session()  # antrean kosong -> terminate sekarang (tanpa idle)
                elif _prewarm_req is not None:
                    _start_prewarm_session()  # boot pod pre-warm (antrean kosong)
                time.sleep(2)
                continue
            if job["status"] == "preparing" or (job.get("params_json") and
                                                json.loads(job["params_json"] or "{}").get("source_url")
                                                and not job.get("material_path")):
                if not _prepare_material(job):
                    continue
                job = db.get_job(job["id"])
                if job is None or job["status"] == "fallback":
                    continue
                if job.get("cancel_requested"):
                    db.update_job(job["id"], status="cancelled",
                                  error="dibatalkan oleh pemanggil",
                                  finished_at=time.time())
                    _log_job(job, "cancelled", note="cancel_preparing")
                    _cleanup_job_files(job)
                    continue
            _process(job)
        except Exception:
            time.sleep(3)
