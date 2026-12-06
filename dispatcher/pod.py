"""Manajer sesi pod: buat pod -> probe NVENC -> jalankan job via SSH/SCP -> ambil hasil.

Satu pod memproses beberapa job berurutan; antrean kosong -> pod langsung diterminasi
(keputusan mas 2026-12-06: tanpa masa idle).
"""
import json
import subprocess
import time
from pathlib import Path

from . import config, materials, runpod

WORKER_LOCAL = config.BASE_DIR / "pod_image" / "pod_worker.py"
UPLOADER_LOCAL = config.BASE_DIR / "pod_image" / "uploader.py"
# LD_LIBRARY_PATH untuk sesi SSH pod: kumpulkan SEMUA dir lib wheel nvidia
# (site-packages/nvidia/*/lib) via glob sysconfig. JANGAN pakai
# os.path.dirname(pkg.__file__): nvidia.cublas/cudnn adalah paket namespace
# (__file__ = None) -> snippet lama menghasilkan path kosong dan worker
# gagal 'libcublas.so.12 is not found' (terbukti 2026-12-06). pod_worker
# juga mem-bootstrap pustaka ini sendiri; ini lapisan kedua.
LD = ("export LD_LIBRARY_PATH=$(python3 -c \"import glob,os,sysconfig;"
      "print(':'.join(sorted(glob.glob(os.path.join("
      "sysconfig.get_paths()['purelib'],'nvidia','*','lib')))))\" 2>/dev/null)"
      ":$LD_LIBRARY_PATH;")


class PodError(RuntimeError):
    pass


def _pilih_worker(session):
    """Pilih worker pod yang menjalankan job.

    Worker repo SELALU sumber kebenaran. Insiden 2026-12-07 (verifikasi
    wex: overlay GPU BELUM LULUS): image pod
    ghcr.io/yogaad/render-gpu-worker:latest terakhir dibangun 6 Des 10:27,
    SEBELUM dukungan ASS overlay (fb86118, 7 Des 00:43). Kode lama memakai
    worker baked-in /opt/worker/pod_worker.py bila ada di pod dan HANYA
    scp worker segar bila tidak ada — jadi worker basi (tanpa cabang ASS)
    berjalan, ASS di job.json diabaikan, pod jatuh ke jalur SRT, watermark
    hilang. Perilaku baru: worker + uploader segar dari repo SELALU di-scp
    dulu; /opt/worker hanya cadangan bila scp gagal (dan bila cadangan itu
    pun tidak ada, error diteruskan — lebih baik job gagal daripada render
    diam-diam tanpa watermark).
    """
    try:
        session.scp_to(WORKER_LOCAL, "/root/pod_worker.py")
        session.scp_to(UPLOADER_LOCAL, "/root/uploader.py")
        return "/root/pod_worker.py"
    except PodError:
        probe = session.ssh(
            "test -f /opt/worker/pod_worker.py && echo ada || echo tidak",
            timeout=30)
        if "ada" in (probe.stdout or ""):
            return "/opt/worker/pod_worker.py"
        raise


def _ssh_args(ip, port, user="root"):
    return ["ssh", "-i", str(config.SSH_KEY), "-p", str(port),
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ConnectTimeout=10", f"{user}@{ip}"]


def _scp_args(port):
    return ["scp", "-i", str(config.SSH_KEY), "-P", str(port),
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null"]


class PodSession:
    def __init__(self, client, pod_id, gpu, rate, cloud="COMMUNITY"):
        self.client = client
        self.pod_id = pod_id
        self.gpu = gpu
        self.rate = rate
        self.cloud = cloud  # COMMUNITY | SECURE (fallback terakhir, mas 15:07)
        self.started_at = time.time()
        self.ip = None
        self.port = None
        self.user = "root"
        self.nvenc = None
        # Akuntansi UMUR PENUH pod (mas 2026-12-06 10:32): biaya job dihitung
        # dari create -> terminate terkonfirmasi, bukan jendela eksekusi.
        self.billed_through_s = 0.0   # detik umur pod yang sudah dibebankan ke job-job sesi ini
        self.balance_before = None    # saldo API tepat sebelum pod dibuat (diisi service)
        self.served = []              # id job yang dilayani sesi ini, berurutan
        self.terminated_at = None
        self.terminated_confirmed = False
        self.stock_wait_s = 0.0       # detik berburu stok s/d sesi siap (diisi service)

    @property
    def elapsed_s(self):
        return time.time() - self.started_at

    def cost_so_far(self):
        return self.elapsed_s / 3600.0 * self.rate

    def wait_ssh(self, timeout=240):
        deadline = time.time() + timeout
        while time.time() < deadline:
            pod = self.client.get_pod(self.pod_id)
            ep = runpod.ssh_endpoint(pod)
            if ep:
                self.ip, self.port, self.user = ep
                r = self.ssh("true", timeout=15, check=False)
                if r.returncode == 0:
                    return
            time.sleep(5)
        raise PodError("pod tidak siap SSH dalam batas waktu")

    def ssh(self, cmd, timeout=120, check=True):
        r = subprocess.run(_ssh_args(self.ip, self.port, self.user) + [cmd],
                           capture_output=True, text=True, timeout=timeout)
        if check and r.returncode != 0:
            raise PodError(f"ssh gagal ({r.returncode}): {r.stderr[-300:]}")
        return r

    def scp_to(self, local, remote):
        r = subprocess.run(_scp_args(self.port) + [str(local), f"{self.user}@{self.ip}:{remote}"],
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise PodError(f"scp upload gagal: {r.stderr[-300:]}")

    def scp_from(self, remote, local):
        r = subprocess.run(_scp_args(self.port) + ["-r", f"{self.user}@{self.ip}:{remote}", str(local)],
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise PodError(f"scp download gagal: {r.stderr[-300:]}")

    def bootstrap(self):
        """Hanya untuk image tanpa worker bawaan (mode tes dgn image pytorch benchmark)."""
        self.ssh("apt-get update -qq && apt-get install -y -qq ffmpeg >/dev/null 2>&1; "
                 "pip install -q faster-whisper nvidia-cublas-cu12 nvidia-cudnn-cu12", timeout=600)

    def probe_nvenc(self):
        """NVENC tidak dijamin di Community Cloud (host 3090 benchmark gagal) -> tes encode nyata.

        Timeout 45 dtk: sisakan ruang agar pod yang gagal SUDAH diterminasi
        <60 dtk sejak probe mulai (keputusan mas 2026-12-06 10:15)."""
        cmd = ("ffmpeg -hide_banner -v error -f lavfi -i testsrc=duration=1:size=256x256:rate=5 "
               "-c:v h264_nvenc -f null - && echo NVENC_OK || echo NVENC_FAIL")
        r = self.ssh(cmd, timeout=45, check=False)
        self.nvenc = "NVENC_OK" in (r.stdout or "")
        return self.nvenc

    def run_job(self, job, budget_s):
        """Jalankan satu job di pod. Mengembalikan dict result.json dari worker pod."""
        jid = job["id"]
        params = json.loads(job["params_json"] or "{}")
        remote_dir = f"/root/rg-jobs/{jid}"
        self.ssh(f"mkdir -p {remote_dir}/out", timeout=30)

        material_entries = []
        self.last_transfer = {"mode": config.TRANSFER_MODE}
        if job.get("material_path"):
            # Bahan disajikan dari PATH ASLINYA (volume ytclip read-only dsb) —
            # token streaming langsung, TANPA menyalin ke folder job
            # (keputusan mas 2026-12-06; lihat dispatcher/materials.py).
            local = materials.serve_path(job["material_path"])
            name = local.name
            self.last_transfer["source"] = materials.classify(local)
            self.last_transfer["material_mode"] = "direct"
            if config.TRANSFER_MODE == "http":
                # nginx memetakan /render-jobs/{token} -> /f/{token} di dispatcher
                url = materials.download_url(job)
                material_entries.append({"name": name, "url": url})
            else:
                size = local.stat().st_size
                t0 = time.time()
                self.scp_to(str(local), f"{remote_dir}/{name}")
                dt = max(time.time() - t0, 0.01)
                self.last_transfer["up_MBps"] = round(size / 1e6 / dt, 2)
                material_entries.append({"name": name, "path": f"{remote_dir}/{name}"})
        for extra in params.get("extra_files", []):
            name = Path(extra).name
            self.scp_to(extra, f"{remote_dir}/{name}")

        result_dir = Path(config.RESULTS_DIR) / jid
        result_dir.mkdir(parents=True, exist_ok=True)
        job_spec = {"id": jid, "kind": job["kind"], "params": params,
                    "materials": material_entries}
        if config.TRANSFER_MODE == "http":
            # Hasil balik diunggah WORKER sendiri lewat SATU token unggah ke
            # direktori hasil job ini (uploader tunggal + resume di sisi pod).
            from . import db
            up_token = db.create_token(jid, str(result_dir), "upload")
            job_spec["upload_url"] = f"{config.PUBLIC_BASE}/{up_token}"
        spec_local = Path(config.JOBS_DIR) / f"{jid}-spec.json"
        spec_local.write_text(json.dumps(job_spec))
        self.scp_to(spec_local, f"{remote_dir}/job.json")
        spec_local.unlink(missing_ok=True)

        worker_path = _pilih_worker(self)

        run = (f"cd {remote_dir} && {LD} timeout {int(budget_s)} "
               f"python3 {worker_path} --job job.json --out out > run.log 2>&1; "
               f"echo EXIT:$?; tail -3 run.log")
        r = self.ssh(run, timeout=budget_s + 120, check=False)
        if "EXIT:0" not in (r.stdout or ""):
            tail = self.ssh(f"tail -5 {remote_dir}/run.log", timeout=30, check=False).stdout
            raise PodError(f"worker pod gagal: {tail.strip()[-300:]}")

        result_file = result_dir / "result.json"
        if config.TRANSFER_MODE == "http":
            # Worker sudah mengunggah semua hasil (termasuk result.json)
            # sebelum prosesnya keluar; tunggu sebentar untuk keamanan.
            deadline = time.time() + 180
            while not result_file.exists() and time.time() < deadline:
                time.sleep(2)
            if not result_file.exists():
                raise PodError("hasil HTTP tidak tiba: result.json tidak ditemukan")
        else:
            t0 = time.time()
            self.scp_from(f"{remote_dir}/out/.", str(result_dir))
            dt = max(time.time() - t0, 0.01)
            total = sum(f.stat().st_size for f in result_dir.rglob("*") if f.is_file())
            self.last_transfer["down_MBps"] = round(total / 1e6 / dt, 2)
        self.ssh(f"rm -rf {remote_dir}", timeout=30, check=False)
        if not result_file.exists():
            raise PodError("result.json tidak ditemukan di hasil pod")
        result = json.loads(result_file.read_text())
        stats_file = result_dir / "upload_stats.json"
        if stats_file.exists():
            try:
                up = json.loads(stats_file.read_text())
                if up.get("MBps"):
                    self.last_transfer["down_MBps"] = up["MBps"]
            except Exception:
                pass
        result["_result_dir"] = str(result_dir)
        return result

    def terminate(self):
        self.client.terminate(self.pod_id)

    def lifetime_s(self):
        """Umur penuh pod: create -> terminate terkonfirmasi (atau sekarang
        bila belum diterminasi)."""
        return (self.terminated_at or time.time()) - self.started_at

    def terminate_and_confirm(self, timeout=30):
        """Terminate lalu TUNGGU konfirmasi API bahwa pod benar-benar hilang;
        cap waktu konfirmasi menjadi akhir umur pod untuk akuntansi biaya."""
        try:
            self.client.terminate(self.pod_id)
        except Exception:
            pass
        ok = True
        fn = getattr(self.client, "confirm_terminated", None)
        if fn is not None:
            try:
                ok = bool(fn(self.pod_id, timeout=timeout))
            except Exception:
                ok = False
        self.terminated_confirmed = ok
        self.terminated_at = time.time()
        return self.terminated_at


class MockSession:
    """Sesi pod palsu untuk tes: hasil dibuat lokal tanpa pod sungguhan."""

    def __init__(self, gpu):
        self.pod_id = "mockpod"
        self.gpu = gpu
        self.rate = 0.0
        self.started_at = time.time()
        self.nvenc = True
        self.last_transfer = {"mode": "mock"}
        self.last_budget = None
        self.billed_through_s = 0.0
        self.balance_before = None
        self.served = []
        self.terminated_at = None
        self.terminated_confirmed = False
        self.stock_wait_s = 0.0

    @property
    def elapsed_s(self):
        return time.time() - self.started_at

    def cost_so_far(self):
        return 0.0

    def run_job(self, job, budget_s):
        self.last_budget = budget_s
        params = json.loads(job["params_json"] or "{}")
        transcript = {
            "text": "[mock] transkrip percobaan",
            "language": params.get("language", "id"),
            "duration": 12.0,
            "segments": [{"id": 0, "start": 0.0, "end": 2.0,
                          "text": "[mock] transkrip percobaan",
                          "words": [{"word": "[mock]", "start": 0.0, "end": 0.8},
                                    {"word": "transkrip", "start": 0.9, "end": 2.0}]}],
            "words": [{"word": "[mock]", "start": 0.0, "end": 0.8},
                      {"word": "transkrip", "start": 0.9, "end": 2.0}],
        }
        if job["kind"] == "asr":
            return {"ok": True, "kind": "asr", "transcript": transcript}
        return {"ok": True, "kind": "render",
                "outputs": [{"file": "clip-001.mp4", "nvenc": True}]}

    def terminate(self):
        pass

    def lifetime_s(self):
        return (self.terminated_at or time.time()) - self.started_at

    def terminate_and_confirm(self, timeout=30):
        self.terminated_confirmed = True
        self.terminated_at = time.time()
        return self.terminated_at
