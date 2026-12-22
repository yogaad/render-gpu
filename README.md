# render-gpu

Satu tempat untuk merender video project (Remotion, HyperFrames, ffmpeg, ytclip) di
GPU RunPod Serverless, dengan satu dashboard untuk antrean, biaya, dan project.

```
project (samurai3d, story-ai, ytclip, ...)
   │  POST /jobs/bundle  (folder project .tar.gz + perintah render)
   ▼
server imeijistudio: render-gpu  ──►  RunPod Serverless (1 image umum)
   antrean SQLite, batas biaya,        unduh bundel lewat /f/{token},
   dashboard di port 47210        ◄──  jalankan perintah, unggah hasil
   │
   ▼
hasil di results/<job_id>/, bisa diunduh lewat API atau dashboard
```

Server tetap jadi pengatur, gudang file, dan dashboard. RunPod hanya dipakai untuk
render, dan worker mati sendiri setelah 5 detik menganggur (tidak ditagih saat diam).

## Isi repo

| Path | Isi |
|---|---|
| `app/` | server FastAPI: API job, loop pengirim ke RunPod, dashboard (`app/static/dashboard.html`) |
| `worker/` | image RunPod Serverless: `handler.py`, render ytclip (`ytclip_render.py`), Whisper opsional (`asr.py`) |
| `scripts/kirim_job.py` | CLI untuk project lain: bungkus folder, kirim, tunggu, unduh hasil |
| `scripts/tes_endpoint.py` | tes endpoint RunPod langsung tanpa server (bundel kecil, hasil di respons) |
| `tests/` | tes end-to-end lokal dengan RunPod tiruan (tanpa biaya) |
| `docker-compose.yml`, `Dockerfile` | menjalankan server di imeijistudio |
| `.github/workflows/` | `deploy.yml` (deploy server saat push `master`), `build-worker-image.yml` (build image worker, manual) |

## 1. Siapkan server

1. Isi env file di luar repo (contoh lengkap di `config.env.example`):

   ```bash
   mkdir -p ~/.config/render-gpu
   nano ~/.config/render-gpu/dispatcher.env     # RUNPOD_API_KEY, RG_ENDPOINT_ID, RG_PUBLIC_BASE
   chmod 600 ~/.config/render-gpu/dispatcher.env
   ```

   Variabel lama versi pod (RG_EXECUTOR, RG_POD_IMAGE, dll.) boleh dibiarkan, tidak dibaca lagi.

2. Buka jalur `/f/` ke internet supaya worker RunPod bisa menarik bahan dan mengunggah
   hasil. Hanya `/f/` yang dibuka. Dashboard dan API tetap di `127.0.0.1`. Contoh nginx:

   ```nginx
   location /render-jobs/ {
       proxy_pass http://127.0.0.1:47210/f/;
       client_max_body_size 4g;
       proxy_request_buffering off;
       proxy_buffering off;
       proxy_read_timeout 900s;
   }
   ```

   Lalu `RG_PUBLIC_BASE=https://imeijistudio.org/render-jobs`. Kalau domain lewat proxy
   Cloudflare (awan oranye), unggahan di atas 100 MB per file ditolak Cloudflare. Pakai
   subdomain tanpa proxy untuk jalur ini kalau hasil render atau bundel lebih besar.

3. Jalankan:

   ```bash
   cd ~/render-gpu
   sudo docker compose up -d --build
   curl http://127.0.0.1:47210/health
   ```

4. Buka dashboard dari laptop lewat tunnel SSH (atau Tailscale):

   ```bash
   ssh -L 47210:127.0.0.1:47210 imeijistudio@<server>
   # lalu buka http://127.0.0.1:47210/
   ```

## 2. Build dan push image worker

Image dibangun di GitHub Actions karena disk server sempit.

1. GitHub → Actions → **build-worker-image** → Run workflow (pilih branch). Centang
   `with_whisper` hanya kalau ytclip butuh transkripsi GPU.
2. Setelah selesai, ringkasan job menulis tag image, contoh
   `ghcr.io/yogaad/render-gpu-serverless:<sha>`.
3. Sekali saja, jadikan package PUBLIC supaya RunPod bisa menarik image tanpa
   kredensial: https://github.com/users/yogaad/packages/container/render-gpu-serverless/settings

Build lokal (kalau ada Docker):

```bash
docker build -t render-gpu-serverless worker/                          # tanpa Whisper
docker build --build-arg WITH_WHISPER=1 -t render-gpu-serverless worker/
```

Isi image: Python 3.12 + SDK `runpod` + Pillow + numpy, Node 22 + npm, Chromium (`/usr/bin/chromium`,
juga di env `CHROME_PATH` dan `PUPPETEER_EXECUTABLE_PATH`), ffmpeg Debian dengan
`h264_nvenc`, font DejaVu dan Noto Color Emoji.

## 3. Buat endpoint RunPod Serverless

RunPod → Serverless → **New Endpoint** → Custom → Docker image:

| Setting | Nilai |
|---|---|
| Container image | `ghcr.io/yogaad/render-gpu-serverless:<sha>` (pakai tag sha, bukan `latest`) |
| GPU | tier 16 GB, centang RTX 4000 Ada, A4500, A4000 (urutan prioritas itu) |
| Active (min) workers | 0 |
| Max workers | 1 |
| Idle timeout | 5 detik |
| Execution timeout | 3100 detik (setara batas $0,50 per job di $0,58/jam) |
| FlashBoot | aktif |
| Container disk | 20 GB |

Salin Endpoint ID ke `RG_ENDPOINT_ID`, restart server (`sudo docker compose up -d`).

**Tes endpoint sebelum server siap.** `scripts/tes_endpoint.py` mengirim bundel langsung
di request dan menerima hasil di respons (bundel maks 7 MB, hasil maks 13 MB):

```bash
RUNPOD_API_KEY=... python3 scripts/tes_endpoint.py --endpoint <id> --dir ~/story-ai-editor \
  --exclude ".git,tools,docs,tests,skill,work,output,fonts/NotoColorEmoji.ttf" \
  --command '[ -f fonts/NotoColorEmoji.ttf ] || ln -s /usr/share/fonts/truetype/noto/NotoColorEmoji.ttf fonts/NotoColorEmoji.ttf; JOBS=$(nproc) ./render.sh --tanpa-preview 2' \
  --outputs "output/part2_R2_v2.mp4,output/part2_sheet.png" --out ./hasil-tes
```
Kalau urutan GPU diubah, samakan `RG_GPU_PRIORITY` supaya label fallback di dashboard benar.

## 4. Kirim job dari project lain

Satu job = satu folder project yang dibungkus `.tar.gz` + satu perintah. Worker
mengekstrak bundel, menjalankan perintah dengan `bash -lc` di folder itu, lalu
mengunggah semua file yang cocok dengan pola `outputs` (bawaan `out/**/*`).

### Cara termudah: `scripts/kirim_job.py`

Cukup Python 3 + curl, bisa disalin ke project mana pun.

```bash
# Remotion
python3 scripts/kirim_job.py --app samurai3d --label ep02 --dir ~/samurai3d \
  --command "npm ci && npx remotion render src/index.ts Main out/ep02.mp4 --browser-executable=/usr/bin/chromium" \
  --outputs "out/*.mp4" --download ./hasil

# story-ai-editor (Python + Pillow + ffmpeg, tanpa GPU); font emoji diambil dari image
python3 scripts/kirim_job.py --app story-ai --label part2 --dir ~/story-ai-editor \
  --exclude ".git,tools,docs,tests,skill,work,output,fonts/NotoColorEmoji.ttf" \
  --command '[ -f fonts/NotoColorEmoji.ttf ] || ln -s /usr/share/fonts/truetype/noto/NotoColorEmoji.ttf fonts/NotoColorEmoji.ttf; JOBS=$(nproc) ./render.sh --tanpa-preview 2' \
  --outputs "output/part2_R2_v2.mp4,output/part2_sheet.png" --download ./hasil

# ffmpeg saja
python3 scripts/kirim_job.py --app story-ai --label naskah2 --dir ./naskah2 \
  --command "mkdir -p out && ffmpeg -i in.mp4 -c:v h264_nvenc -b:v 6M out/final.mp4" --outputs "out/final.mp4"
```

`.git` dan `node_modules` tidak ikut dikirim (`--exclude` untuk mengubah), jadi
perintah biasanya diawali `npm ci`. Pakai `--server http://127.0.0.1:47210` di server
atau lewat tunnel, dan `--key` kalau `RG_API_KEY` diisi.

### Lewat HTTP langsung

```bash
curl -X POST http://127.0.0.1:47210/jobs/bundle \
  -H "x-app: orbquoted" \
  -F "file=@project.tar.gz" \
  --form-string "command=npm ci && npm run render" \
  --form-string "outputs=out/*.mp4" \
  --form-string "label=quote-0142"
# -> {"id": "...", "status": "queued"}

curl http://127.0.0.1:47210/jobs/<id>                       # status, progress, biaya, hasil
curl -O http://127.0.0.1:47210/jobs/<id>/files/out__quote.mp4
```

Field opsional: `workdir` (subfolder tempat perintah jalan), `timeout_s`, `env` (JSON).
Nama file hasil memakai path relatif dengan `/` diganti `__` (`out/a.mp4` → `out__a.mp4`).

**Progress di dashboard.** Baris `Rendered 120/300` dari Remotion dibaca otomatis.
Perintah lain bisa mencetak `RG_PROGRESS 0.42 teks bebas` (angka 0–1).

### Status job

`queued` (antre di server) → `running` (dikirim ke RunPod, tampil "Nunggu worker" selama
worker boot) → `done` | `failed` | `cancelled` | `fallback`. `fallback` berarti job tidak
dikirim (batas harian tercapai atau RunPod menolak), jadi project sebaiknya render lokal.

### Saklar render cloud per project

Tiap project punya saklar **Render cloud** di tabel project dashboard. Sebelum render,
project tanya statusnya, lalu pilih jalur:

| Jawaban | Yang dilakukan project |
|---|---|
| `"cloud": true` | kirim bundel ke render-gpu (`kirim_job.py` / `POST /jobs/bundle`), tunggu, ambil hasil |
| `"cloud": false` | render di mesin sendiri pakai image Docker worker yang sama |
| server tidak bisa dihubungi / error / timeout | render lokal + tulis peringatan di log |

Project yang belum pernah tanya otomatis terdaftar dengan saklar **mati** dan langsung
muncul di dashboard, jadi saklarnya bisa dinyalakan dari sana. Saklar hanya bisa diubah
dari dashboard (`POST`, ikut terbuka hanya di `127.0.0.1`/tunnel seperti tombol lain).

```bash
curl -s -H "x-api-key: $RG_API_KEY" http://127.0.0.1:47210/projects/story-ai/cloud
# -> {"app": "story-ai", "cloud": false, "updated_at": 1766416000.0, "registered_now": false}
```

Contoh di skrip render project (bash), dengan fallback ke lokal:

```bash
RG=${RG_SERVER:-http://127.0.0.1:47210}
mode=$(curl -fsS --max-time 5 -H "x-api-key: ${RG_API_KEY:-}" "$RG/projects/story-ai/cloud" \
       | python3 -c 'import sys,json; print("cloud" if json.load(sys.stdin)["cloud"] else "lokal")' \
       2>/dev/null) || { echo "PERINGATAN: render-gpu tidak bisa dihubungi, render lokal" >&2; mode=lokal; }
if [ "$mode" = cloud ]; then
  python3 kirim_job.py --app story-ai --dir . --command "./render.sh" --outputs "output/*.mp4" --download ./output
else
  docker run --rm -v "$PWD":/work -w /work ghcr.io/yogaad/render-gpu-serverless:<tag> bash -lc "./render.sh"
fi
```

Pakai tag image yang sama dengan endpoint supaya hasil cloud dan lokal identik. Nama
project: huruf, angka, `.`, `_`, `-`, maks 64 karakter (sama dengan header `x-app`).

## 5. API

| Method | Path | Fungsi |
|---|---|---|
| GET | `/` | dashboard |
| GET | `/api/dashboard` | data dashboard (JSON) |
| GET | `/health` | status server, biaya hari ini |
| POST | `/jobs/bundle` | multipart: `file`, `command`, `outputs`, `label`, `workdir`, `timeout_s`, `env` |
| POST | `/jobs` | JSON `{kind, material_path, params, label}` untuk file yang sudah ada di server |
| GET | `/jobs/{id}` | status + hasil |
| POST | `/jobs/{id}/cancel` | batalkan (header `x-app`, kalau dikirim, harus sama dengan pemilik job) |
| POST | `/jobs/{id}/retry` | kirim ulang dengan bahan yang sama |
| GET | `/jobs/{id}/files/{name}` | unduh hasil |
| GET | `/projects/{app}/cloud` | status saklar render cloud (project baru otomatis terdaftar, mati); butuh kunci kalau `RG_API_KEY` diisi |
| POST | `/projects/{app}/cloud` | JSON `{"cloud": true\|false}`, dipakai saklar dashboard |
| POST | `/v1/audio/transcriptions` | transkripsi sinkron kompatibel OpenAI (butuh `RG_ASR_ENABLED=1`) |
| GET/POST | `/f/{token}` | tautan sementara untuk worker (tarik bahan, unggah hasil) |

Header `x-app` = nama project di dashboard. Kalau `RG_API_KEY` diisi, `POST /jobs*` dan
transkripsi, dan `GET /projects/{app}/cloud` wajib `Authorization: Bearer <kunci>`
(atau `x-api-key: <kunci>`).

### Kontrak ytclip (tetap sama)

ytclip memakai `POST /jobs` dengan `kind: "render"`, `material_path` di volume
`/opt/ytclip-v2/data`, `params.clips[]` (start, end, crop, ass/srt, logo, intro), header
`x-app: ytclip` dan `x-batch-id`. Hasil tetap di `results/<job_id>/<file>` dan
`result.outputs[].nvenc`. ytclip menyalakannya dengan `RENDER_GPU_ENABLED=1`.

Transkripsi GPU (`ASR_GPU_ENABLED=1` di ytclip) butuh image `with_whisper` dan
`RG_ASR_ENABLED=1`. Selama mati, endpoint membalas 503 dan ytclip memakai jalur
cadangannya.

## 6. Dashboard

Satu halaman (desain opsi C, ringkas satu layar), segar otomatis tiap 3 detik:

- ringkasan hari ini: jalan/nunggu, selesai/gagal, biaya, waktu GPU, rata-rata waktu
  kirim ke RunPod, pemakaian batas harian, saldo RunPod
- antrean + riwayat: status, GPU (label **fallback** kalau bukan GPU pertama), waktu
  nunggu worker / kirim, estimasi vs waktu nyata, biaya, tombol Batalkan / Ulangi / Unduh
- biaya per project hari ini, biaya 7 hari, pemakaian GPU dan fallback
- tabel project: saklar render cloud (Cloud/Lokal), render hari ini, 7 hari, biaya 7 hari,
  rata-rata durasi, render terakhir

Estimasi durasi = rata-rata 10 job selesai terakhir dari project dan jenis yang sama.
Di layar HP, tabel berubah jadi kartu per baris.

## 7. Biaya dan batas

- Biaya per job = (waktu kerja worker + idle 5 detik) × `RG_GPU_RATE_USD_HR`. Ini
  estimasi. Waktu boot worker tidak terbaca terpisah dari waktu antre, jadi tidak
  dihitung. Angka pasti ada di saldo RunPod (ikut tampil di dashboard).
- Batas per job `RG_MAX_JOB_USD` ($0,50): dikirim ke RunPod sebagai execution timeout,
  dan server membatalkan job yang melewatinya.
- Batas harian `RG_MAX_DAY_USD` ($1, hari WIB): job baru yang membuat total melewati
  batas langsung berstatus `fallback`.
- `RG_MAX_IN_FLIGHT` (2): job yang dikirim ke RunPod sekaligus. Sisanya antre di server
  supaya batas harian dicek sebelum job dikirim.
- Bundel dan hasil dihapus setelah `RG_KEEP_DAYS` (7) hari. File di volume ytclip tidak
  pernah disentuh.

## 8. Tes lokal

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q                     # butuh ffmpeg di PATH
```

Tes menyalakan server asli dan RunPod tiruan yang menjalankan `worker/handler.py` di
thread lokal: bundel sukses/gagal/ulangi, render ytclip dengan ffmpeg nyata, batal,
batas harian, kunci API, file di luar folder izin, bundel jahat (`../`), data dashboard.

Coba dashboard tanpa RunPod:

```bash
RG_RUNPOD_BACKEND=mock .venv/bin/uvicorn app.main:app --port 47210
python3 scripts/kirim_job.py --app coba --dir ./folder --command "bash render.sh"
```

## 9. Deploy otomatis

Push ke `master` menjalankan `deploy.yml` di runner self-hosted berlabel `render-gpu`
di server (checkout `~/render-gpu`, `docker compose build && up -d`, cek `/health`).
Mendaftarkan runner baru: GitHub repo → Settings → Actions → Runners → New self-hosted
runner, ikuti perintahnya di server, beri label `render-gpu`, lalu pasang sebagai service
(`sudo ./svc.sh install && sudo ./svc.sh start`). Push ke `develop` tidak men-deploy apa pun.

## Catatan versi ini (22 Des 2026)

Versi pod lama (Community Cloud lewat SSH) diganti total. Yang dibuang: pod + SSH/SCP,
perburuan stok GPU dan katalog harga, probe NVENC, pre-warm (`/prewarm`), reaper pod
yatim, watchdog umur pod, unduhan `params.source_url` via yt-dlp, alias endpoint
transkripsi (`/`, `/audio/transcriptions`, `/transcriptions`). Antrean pakai file baru
`data/render.db`. File lama `data/queue.db` tidak dibaca dan aman dihapus setelah
versi ini jalan. Rincian ada di `docs/changelog/2026-12-22.md`.
