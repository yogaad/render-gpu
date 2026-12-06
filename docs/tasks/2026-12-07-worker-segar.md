# Worker pod segar dari repo (insiden overlay GPU 2026-12-07)

## Ringkasan
Verifikasi wex (03:30): render GPU ber-watermark BELUM LULUS — pod RTX A4000
memakai jalur SRT, bukan ASS overlay, padahal job.json membawa ASS lengkap
(dialogue Src `youtube.com/@wex-test` + Brand `WEX-TEST` terverifikasi di
params_json ledger). Render lokal fallback menampilkan watermark dengan benar.

## Akar masalah (terbukti)
1. Dispatcher boot pod dari image custom `ghcr.io/yogaad/render-gpu-worker:latest`
   (`RG_POD_IMAGE` di dispatcher.env).
2. Image itu terakhir dibangun **2026-12-06 10:27 WIB** (terbukti via GHCR API:
   config `created: 2026-12-06T03:27:18Z`) — SEBELUM dukungan ASS overlay
   masuk master di `fb86118` (2026-12-07 00:43).
3. Workflow `build-pod-image.yml` hanya terpicu push ke `develop` (+ manual
   dispatch) — tapi sejak aturan basis master (mas, 2026-12-06 21:28) semua
   kerja di master; merge fb86118 TIDAK pernah membangun ulang image.
4. `PodSession.run_job` memakai worker baked-in `/opt/worker/pod_worker.py`
   bila ada di pod, dan HANYA scp worker segar dari repo bila tidak ada.
   Image custom selalu punya `/opt/worker` (basi, tanpa cabang ASS) — jadi
   worker basi berjalan, `clip["ass"]` diabaikan, pod jatuh ke `elif
   clip.get("subtitles", True)` → SRT. Watermark hilang diam-diam.

## Perbaikan (branch ini)
- `dispatcher/pod.py`: helper baru `_pilih_worker(session)` — worker +
  uploader segar dari repo SELALU di-scp dulu (`/root/pod_worker.py`);
  `/opt/worker/pod_worker.py` hanya cadangan bila scp gagal; bila cadangan
  pun tidak ada, error diteruskan (lebih baik job gagal daripada render
  diam-diam tanpa watermark). `run_job` memanggilnya.
- `.github/workflows/build-pod-image.yml`: pemicu `branches: [develop]` →
  `[master]` (develop sudah tidak dipakai).
- `tests/test_worker_segar.py` (3 tes): segar dipakai walau /opt ada;
  fallback /opt bila scp gagal; gagal total bila keduanya tidak ada.

## Verifikasi
- Suite penuh: **76 passed** (70 base master + 3 overlay + 3 baru), 86 dtk.
- Bukti image basi: GHCR config created 2026-12-06T03:27:18Z < fb86118
  2026-12-07 00:43.

## Tindak lanjut (setelah merge + deploy)
- Rebuild image via workflow_dispatch build-pod-image.yml (jaga image tetap
  segar; bukan lagi satu-satunya pertahanan).
- wex verifikasi ulang overlay GPU (slot tes berat + prewarm baru): render
  ber-watermark lewat pod harus menampilkan chip + Brand.
- Biaya verifikasi gagal: job $0,0017; hari ini $0,2804 / cap $0,50.

## Aturan yang dipakai
- Branch berbasis master; hash dari `git log origin/<branch> -1` setelah push.
- Suite dijalankan dengan `nice -n 19 ionice -c3`.
