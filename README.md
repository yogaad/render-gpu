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
| `scripts/runpod_job.py` | kirim job langsung ke endpoint RunPod tanpa server (bundel maks 7 MB), log per job, kirim log ke dashboard |
| `templates/render-cloud.yml` | template GitHub Actions untuk project lain: cek saklar, kirim, simpan hasil + log |
| `tests/` | tes end-to-end lokal dengan RunPod tiruan (tanpa biaya) |
| `docker-compose.yml`, `Dockerfile` | menjalankan server di imeijistudio |
| `deploy/nginx-rungpu.conf`, `deploy/setup-rungpu.sh` | nginx + TLS untuk domain publik `rungpu.imeijistudio.org` (skrip pasang sekali) |
| `.github/workflows/` | `deploy.yml` (deploy server saat push `master`), `build-worker-image.yml` (build image worker, manual) |

## 1. Siapkan server

1. Isi env file di luar repo (contoh lengkap di `config.env.example`):

   ```bash
   mkdir -p ~/.config/render-gpu
   nano ~/.config/render-gpu/dispatcher.env     # RUNPOD_API_KEY dan RG_API_KEY
   chmod 600 ~/.config/render-gpu/dispatcher.env
   sudo docker compose up -d --force-recreate render-gpu   # env baru baru terbaca kalau container dibuat ulang
   curl -s http://127.0.0.1:47210/health        # harus api_key_set: true dan endpoint_set: true
   ```

   Yang wajib diisi di file itu hanya dua kunci: `RUNPOD_API_KEY` (dari RunPod → Settings →
   API Keys) dan `RG_API_KEY` (acak panjang, mis. `openssl rand -hex 32`). `RG_ENDPOINT_ID`,
   `RG_PUBLIC_BASE` dan tarif sudah diisi di `docker-compose.yml`. Variabel lama versi pod
   (RG_EXECUTOR, RG_POD_IMAGE, dll.) boleh dibiarkan, tidak dibaca lagi.

2. Buka domain publik `rungpu.imeijistudio.org` (A record ke 103.210.69.40, **DNS only**,
   bukan awan oranye Cloudflare, karena proxy Cloudflare menolak unggahan di atas 100 MB).
   Worker RunPod menarik bahan dan mengunggah hasil lewat `/f/{token}`, dan project lain
   mengirim job lewat API dengan `RG_API_KEY`. Dashboard bisa dilihat siapa saja di
   https://rungpu.imeijistudio.org/, dan pengaturannya dikunci password (bagian 6).

   Pasang sekali di server: `cd ~/render-gpu && bash deploy/setup-rungpu.sh`. Skrip itu
   mengecek DNS, berhenti kalau `rungpu` sudah dipakai config nginx lain, memasang
   `deploy/nginx-rungpu.conf` tanpa menimpa file lain, mengecek `nginx -t` (gagal = file
   dilepas lagi), lalu `certbot --nginx`. Jalur deploy CI hanya boleh `deploy <sha>`, jadi
   langkah ini dijalankan orang yang punya akses shell server. Isinya sama dengan:

   ```bash
   sudo cp deploy/nginx-rungpu.conf /etc/nginx/sites-available/rungpu
   sudo ln -s /etc/nginx/sites-available/rungpu /etc/nginx/sites-enabled/
   sudo nginx -t && sudo systemctl reload nginx
   sudo certbot --nginx -d rungpu.imeijistudio.org     # TLS + redirect ke https
   ```

   Tanpa `RG_API_KEY`, API di domain publik ditutup (503); `/f/` dan `/health` ringkas tetap jalan.

   Yang terjadi di domain publik (nginx mengirim header `X-RG-Public: 1`):

   | Path | Lewat rungpu |
   |---|---|
   | `/f/{token}` | terbuka, token sekali pakai per job |
   | `/health` | tanpa kunci: cuma `ok`, versi, `api_key_set`; dengan kunci: lengkap |
   | `/jobs...`, `GET /projects/{app}/cloud` | wajib `Authorization: Bearer <RG_API_KEY>` |
   | `/`, `/api/dashboard` | terbuka, lihat saja (tanpa tautan unduh hasil) |
   | `/admin/login`, `/admin/logout`, `/admin/status` | terbuka; login pakai `RG_ADMIN_PASSWORD` |
   | `POST /projects/{app}/cloud`, batal/ulangi job dari dashboard | butuh login admin (403 tanpa login) |
   | `/docs`, `/openapi.json` | ditolak (404) |

   Cek dari laptop setelah dipasang:

   ```bash
   curl -s https://rungpu.imeijistudio.org/health -H "Authorization: Bearer $RG_API_KEY"
   curl -s -o /dev/null -w "%{http_code}\n" https://rungpu.imeijistudio.org/   # 200, dashboard lihat saja
   ```

3. Jalankan:

   ```bash
   cd ~/render-gpu
   sudo docker compose up -d --build
   curl http://127.0.0.1:47210/health
   ```

4. Dashboard: buka https://rungpu.imeijistudio.org/ (lihat saja, pengaturan pakai password).
   Lewat tunnel SSH (atau Tailscale) semua pengaturan langsung terbuka tanpa password:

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
juga di env `CHROME_PATH` dan `PUPPETEER_EXECUTABLE_PATH`), ffmpeg 8.1 statis (BtbN) dengan
`h264_nvenc`, font DejaVu dan Noto Color Emoji.

**NVENC tidak selalu ada.** Di host RunPod yang punya banyak GPU, driver 570 ke atas sering
menolak NVENC di kontainer ("OpenEncodeSessionEx failed: unsupported device"). Itu bug driver
NVIDIA, bukan image ini. Worker mengecek NVENC sekali saat nyala, lalu perintah bundel dapat:

| Env | Isi |
|---|---|
| `RG_NVENC` | `1` kalau NVENC jalan, `0` kalau tidak |
| `RG_VCODEC` | `h264_nvenc` atau `libx264` |

Pakai `-c:v "$RG_VCODEC"` di perintah ffmpeg supaya render tetap jalan di GPU mana pun.
Hasil job juga memuat `nvenc: true/false`. ytclip otomatis pindah ke libx264.

## 3. Buat endpoint RunPod Serverless

> Image per project (ramping): lihat [docs/image-per-project.md](docs/image-per-project.md).
> Isi `RG_ENDPOINTS=app=endpoint_id,...` supaya tiap project dikirim ke endpoint dengan
> image-nya sendiri; project lain tetap ke `RG_ENDPOINT_ID`.


RunPod → Serverless → **New Endpoint** → Custom → Docker image:

| Setting | Nilai |
|---|---|
| Container image | `ghcr.io/yogaad/render-gpu-serverless:<sha>` (pakai tag sha, bukan `latest`) |
| GPU (Previous generation) | 16 GB $0,58 (RTX 4000 Ada, A4500, A4000), 24 GB $0,75 (RTX 3090, L4, A5000), 24 GB PRO $1,34 (RTX 4090), 48 GB $1,22 (A40, A6000) |
| Worker priority | Availability (GPU yang stoknya kosong dipakai dulu) |
| Active (min) workers | 0 |
| Max workers | 1 |
| Idle timeout | 5 detik |
| Execution timeout | 3100 detik (batas atas; server mengirim batas per job ±1338 detik = $0,50 di $1,34/jam) |
| FlashBoot | aktif |
| Container disk | 20 GB |

Salin Endpoint ID ke `RG_ENDPOINT_ID`, restart server (`sudo docker compose up -d`).

**Kirim langsung ke endpoint tanpa server.** `scripts/runpod_job.py` mengirim bundel di
dalam request dan menerima hasil di respons (bundel maks 7 MB, hasil maks 13 MB). Tiap job
menulis satu baris log (lihat bagian 7) dan, kalau `RENDER_GPU_URL` + `RG_API_KEY` diisi,
mengirimnya ke dashboard:

```bash
RUNPOD_API_KEY=... python3 scripts/runpod_job.py --endpoint o3qnd6c271n96f --app story-ai \
  --label part2 --dir ~/story-ai-editor --exclude ".git,tools,docs,tests,skill,work,output" \
  --command "bash render.sh --tanpa-preview 2" --outputs "output/*.mp4,output/*_sheet.png" --out ./hasil
```

Endpoint yang dipakai sekarang: `render-gpu`, ID `o3qnd6c271n96f`.

Biaya per job dihitung dengan tarif GPU yang benar-benar dipakai (`RG_GPU_RATES`). GPU
yang belum diketahui, job antre, dan batas $0,50 per job pakai tarif tertinggi
(`RG_GPU_RATE_USD_HR`, $1,34), jadi satu job paling lama ±22 menit. Dashboard menandai job
sebagai *fallback* kalau kebagian GPU mahal (di luar `RG_GPU_PRIORITY`, yaitu 4090, A40,
A6000). Kalau GPU di endpoint diubah, samakan kedua variabel itu.

RTX PRO 4500 Blackwell ($1,15/jam di harga pod) tidak ada di pilihan Serverless, jadi tidak
dipasang. GPU "Latest generation" (32 GB $1,89, dst.) juga tidak dipakai.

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
  --command 'mkdir -p out && ffmpeg -i in.mp4 -c:v "$RG_VCODEC" -b:v 6M out/final.mp4' --outputs "out/final.mp4"
```

`.git` dan `node_modules` tidak ikut dikirim (`--exclude` untuk mengubah), jadi
perintah biasanya diawali `npm ci`. Alamat server bawaan `https://rungpu.imeijistudio.org`
(ubah dengan `RENDER_GPU_URL` atau `--server`, mis. `--server http://127.0.0.1:47210` di
server sendiri). Kunci dari `RG_API_KEY` atau `--key`, wajib lewat domain publik.

Contoh env di project lain (`.env`, jangan di-commit):

```bash
RENDER_GPU_URL=https://rungpu.imeijistudio.org
RG_API_KEY=<kunci dari dispatcher.env server>
```

### Lewat HTTP langsung

```bash
curl -X POST https://rungpu.imeijistudio.org/jobs/bundle \
  -H "Authorization: Bearer $RG_API_KEY" -H "x-app: orbquoted" \
  -F "file=@project.tar.gz" \
  --form-string "command=npm ci && npm run render" \
  --form-string "outputs=out/*.mp4" \
  --form-string "label=quote-0142"
# -> {"id": "...", "status": "queued"}

RG=https://rungpu.imeijistudio.org; AUTH="Authorization: Bearer $RG_API_KEY"
curl -H "$AUTH" $RG/jobs/<id>                                # status, progress, biaya, hasil
curl -H "$AUTH" -O $RG/jobs/<id>/files/out__quote.mp4
```

Field opsional: `workdir` (subfolder tempat perintah jalan), `timeout_s`, `env` (JSON).
Nama file hasil memakai path relatif dengan `/` diganti `__` (`out/a.mp4` → `out__a.mp4`).

**Progress di dashboard.** Baris `Rendered 120/300` dari Remotion dibaca otomatis.
Perintah lain bisa mencetak `RG_PROGRESS 0.42 teks bebas` (angka 0–1).

### Status job

`queued` (antre di server) → `running` (dikirim ke RunPod, tampil "Nunggu worker" selama
worker boot) → `done` | `failed` | `cancelled` | `fallback`. `fallback` berarti job tidak
dikirim (batas harian tercapai atau RunPod menolak), jadi project sebaiknya render lokal.

### Saklar GPU / CPU only per project

Render yang digambar di CPU (orbquoted, story-ai) tidak butuh GPU. Isi endpoint CPU project di
`dispatcher.env`:

```
RG_CPU_ENDPOINTS=orbquoted=1quht568uavsln,mystery-story=ait01zf1cypgon,affiliate-engine=l5o2r1pg3yvy2t,affiliate=l5o2r1pg3yvy2t
```

Kolom **Mesin** di tabel project dashboard lalu menampilkan saklar GPU / CPU only (butuh password
admin lewat domain publik). Project yang punya endpoint CPU mulai di **CPU only**; matikan saklar
untuk kembali ke endpoint GPU. Project tanpa endpoint CPU selalu ke GPU dan saklarnya abu-abu.
Biaya job CPU dihitung dengan `RG_CPU_RATE_USD_HR` (default 0.44). API: `POST /projects/{app}/cpu`
body `{"cpu": true|false}`.

### Saklar render cloud per project

Tiap project punya saklar **Render cloud** di tabel project dashboard. Sebelum render,
project tanya statusnya, lalu pilih jalur:

| Jawaban | Yang dilakukan project |
|---|---|
| `"cloud": true` | kirim bundel ke render-gpu (`kirim_job.py` / `POST /jobs/bundle`), tunggu, ambil hasil |
| `"cloud": false` | render di mesin sendiri pakai image Docker worker yang sama |
| server tidak bisa dihubungi / error / timeout | render lokal + tulis peringatan di log |

Project yang belum pernah tanya otomatis terdaftar dengan saklar **nyala untuk job
pertama** (`"first_auto": true`), jadi render pertamanya langsung ke RunPod. Begitu job
pertama itu **selesai sukses**, saklar mati sendiri; setelah itu pemilik yang mengatur
dari dashboard. Job pertama yang gagal tidak mematikan saklar. Mengubah saklar manual
sebelum job pertama selesai membatalkan aturan otomatis ini. `RG_NEW_PROJECT_CLOUD=0`
= project baru mulai dengan saklar mati (perilaku lama). Saklar diubah dari dashboard
(`POST`; di domain publik butuh login admin, lewat `127.0.0.1`/tunnel langsung).

`GET /projects/{app}/cloud`, header `Authorization: Bearer <RG_API_KEY>` (atau
`x-api-key: <RG_API_KEY>`):

```bash
curl -s -H "Authorization: Bearer $RG_API_KEY" https://rungpu.imeijistudio.org/projects/story-ai/cloud
# -> {"app": "story-ai", "cloud": false, "first_auto": false, "updated_at": 1766416000.0, "registered_now": false}
```

Contoh di skrip render project (bash), dengan fallback ke lokal:

```bash
RG=${RENDER_GPU_URL:-https://rungpu.imeijistudio.org}
mode=$(curl -fsS --max-time 5 -H "Authorization: Bearer ${RG_API_KEY:-}" "$RG/projects/story-ai/cloud" \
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

### Dari GitHub Actions

Salin `templates/render-cloud.yml` ke `<project>/.github/workflows/` dan
`scripts/kirim_job.py` ke `<project>/tools/`, isi bagian ISI (nama project, perintah,
pola hasil). Tambah satu secret di repo project: GitHub → repo → Settings → Secrets and
variables → Actions → New repository secret, nama `RG_API_KEY`, isi sama dengan
`RG_API_KEY` di server. Kunci RunPod tidak perlu ada di GitHub.

Jalankan dari tab Actions → render-cloud → Run workflow. Saklar cloud mati atau server
tidak terhubung: job selesai dengan catatan "render lokal" dan tidak ada yang dikirim ke
RunPod. Hasil dan `runpod-log.jsonl` tersimpan sebagai artifact 30 hari. Runner GitHub
hanya punya isi repo, jadi bahan yang tidak masuk git (mis. rekaman video) tetap dikirim
dari mesin yang menyimpannya dengan `kirim_job.py`.

## 5. API

| Method | Path | Fungsi |
|---|---|---|
| GET | `/` | dashboard |
| GET | `/api/dashboard` | data dashboard (JSON) |
| GET | `/health` | status server, biaya hari ini (lewat domain publik tanpa kunci: ringkas) |
| POST | `/jobs/bundle` | multipart: `file`, `command`, `outputs`, `label`, `workdir`, `timeout_s`, `env` |
| POST | `/jobs` | JSON `{kind, material_path, params, label}` untuk file yang sudah ada di server |
| GET | `/jobs/{id}` | status + hasil |
| POST | `/jobs/{id}/cancel` | batalkan (header `x-app`, kalau dikirim, harus sama dengan pemilik job) |
| POST | `/jobs/{id}/retry` | kirim ulang dengan bahan yang sama |
| GET | `/jobs/{id}/files/{name}` | unduh hasil |
| GET | `/projects/{app}/cloud` | status saklar render cloud (project baru otomatis terdaftar, mati); butuh kunci kalau `RG_API_KEY` diisi |
| POST | `/projects/{app}/cloud` | JSON `{"cloud": true\|false}`, dipakai saklar dashboard |
| POST | `/v1/audio/transcriptions` | transkripsi sinkron kompatibel OpenAI (butuh `RG_ASR_ENABLED=1`) |
| POST | `/jobs/external` | catat job RunPod yang dikirim langsung (`runpod_job.py`): `app`, `runpod_id`, `status` (done/failed/cancelled/timeout), `submitted_at`, `delay_s`, `exec_s`, `gpu`, `nvenc`, `cost_usd`, `error`, `outputs`. Kirim ulang `runpod_id` yang sama = update |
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

Satu halaman (desain opsi C, ringkas satu layar), segar otomatis tiap 3 detik.

**Lihat saja vs pengaturan (opsi A, 23 Des 2026).** Di https://rungpu.imeijistudio.org/
siapa pun bisa melihat dashboard, termasuk nama project, biaya, saldo RunPod dan antrean.
Tautan unduh hasil render disembunyikan. Saklar render cloud dan tombol Batalkan/Ulangi
terkunci (abu-abu). Tombol **Buka pengaturan** di kanan atas membuka jendela password:

- password = `RG_ADMIN_PASSWORD` di `dispatcher.env` (kosong = pengaturan tidak bisa dibuka
  dari domain publik). Setelah diubah: `sudo docker compose up -d --force-recreate render-gpu`.
- salah 5 kali dari satu IP = dikunci 5 menit (`RG_ADMIN_MAX_TRIES`, `RG_ADMIN_LOCK_S`).
- login memberi cookie HttpOnly + SameSite=Strict, berlaku 8 jam (`RG_ADMIN_SESSION_S`).
  Restart server = semua sesi keluar. **Kunci lagi** = keluar.
- lewat `127.0.0.1`/tunnel tidak perlu password.
- API project lain tetap pakai `RG_API_KEY`, tidak berubah.

Isi halaman, urut dari atas (sama dengan mockup opsi A):

- 4 kartu: biaya hari ini (dengan batas harian), job hari ini (gagal / jalan / antre),
  rata-rata tunggu dan eksekusi, waktu down hari ini dengan jamnya
- antrian: project, status, GPU (kuning = di luar daftar GPU murah), tunggu, eksekusi,
  aksi (Batalkan / Ulangi / Unduh, terkunci tanpa login)
- ringkasan harian 7 hari: job, gagal, biaya, rata-rata tunggu dan eksekusi, job libx264,
  periode down (jam mulai sampai selesai), plus total 7 hari
- project: saklar render cloud, saklar GPU / CPU only, biaya 7 hari, job terakhir

Data yang tidak lagi tampil di halaman (biaya per project hari ini, pemakaian GPU,
saldo RunPod, estimasi vs waktu nyata) tetap ada di `/api/dashboard`.

`/api/dashboard` juga memuat ringkasan 7 hari (`days[]`): jumlah job, gagal, biaya,
rata-rata waktu tunggu dan waktu kerja, job yang jatuh ke libx264, dan periode **down**
(`down[]` jam mulai-selesai, `down_minutes`). Job dihitung down kalau antre lebih dari
`RG_DOWN_DELAY_S` (600 detik) atau gagal/timeout sebelum dapat GPU; periode yang tumpang
tindih digabung. Job dari GitHub Actions dan `runpod_job.py` (sumber `external`) ikut di
antrean, biaya dan ringkasan ini.

Estimasi durasi = rata-rata 10 job selesai terakhir dari project dan jenis yang sama.
Di layar HP, tabel berubah jadi kartu per baris.

## 7. Biaya dan batas

- Biaya per job = (waktu kerja worker + idle 5 detik) × tarif GPU yang dipakai (`RG_GPU_RATES`). Ini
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

### Log per job

Server mencatat semua job di database; `kirim_job.py --log` dan `runpod_job.py --log`
juga menulis satu baris JSON per job:

| Kolom | Isi |
|---|---|
| `submitted_at` / `finished_at` | waktu kirim / selesai (epoch) |
| `delay_s` | waktu tunggu di RunPod (antre + boot worker), dari `delayTime` |
| `exec_s` | waktu kerja worker, dari `executionTime` |
| `gpu` | GPU yang dipakai |
| `nvenc` | `true` NVENC, `false` jatuh ke libx264 |
| `cost_usd` | (waktu kerja + idle 5 dtk) × tarif GPU itu |
| `status`, `error` | done / failed / cancelled / timeout + pesan error |
| `runpod_id`, `outputs` | ID job RunPod, file hasil |

`runpod_job.py` membatalkan job yang antre lebih dari `--max-queue` (1800 detik) dan
mencatatnya `timeout` (dihitung down). Log yang belum masuk dashboard (server mati) diberi
`"sent": false`; kirim ulang dengan `runpod_job.py --resend runpod-log.jsonl`.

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

Push ke `master` menjalankan `deploy.yml`: image server dibangun di runner `lydianhome`,
dicek isinya, didorong ke registry lokal `localhost:5000`, lalu dideploy ke imeijistudio
lewat SSH dengan kunci yang hanya boleh menjalankan `deploy <sha>` (skrip
`~/exort/deploy-render-gpu-remote.sh` di server: gerbang slot, antre global, pull + up,
cek `/health`). Push ke `develop` tidak men-deploy apa pun.

### Deploy manual (runner mati atau kuota Actions habis)

```bash
cd ~/render-gpu && git checkout master && git pull --ff-only
APP_VERSION=$(git rev-parse --short HEAD) sudo -E docker compose build
APP_VERSION=$(git rev-parse --short HEAD) sudo -E docker compose up -d --force-recreate render-gpu
curl -s https://rungpu.imeijistudio.org/health
```

Tanpa `APP_VERSION`, `/health` menulis `"version": null`. Itu cuma label, server tetap jalan.

### Kalau ada yang aneh

- `api_key_set: false` di `/health`: baris `RG_API_KEY=` belum ada atau masih kosong di
  `~/.config/render-gpu/dispatcher.env`. Isi, lalu `sudo docker compose up -d --force-recreate render-gpu`.
  `docker compose restart` tidak membaca ulang env file.
- `endpoint_set: false`: `RG_ENDPOINT_ID` kosong (bawaan compose: `o3qnd6c271n96f`).
- Dashboard menulis "RunPod tidak bisa dibaca: ... 403" (atau 401): `RUNPOD_API_KEY` tidak punya izin
  ke endpoint. render-gpu memanggil `api.runpod.ai/v2/<endpoint>/run` (POST), `/status/<id>`,
  `/cancel/<id>` (POST) dan `/health`, plus GraphQL `myself.clientBalance` untuk saldo. Buat kunci
  di RunPod → Settings → API Keys dengan izin **All**, atau **Restricted** dengan endpoint
  `render-gpu` diberi **Read/Write**. Kunci **Read Only** tidak bisa mengirim atau membatalkan job.
  Kunci harus dari akun (atau tim) yang punya endpoint itu. Ganti di `dispatcher.env`, lalu
  `sudo docker compose up -d --force-recreate render-gpu`. Dengan kunci Restricted, saldo bisa tampil
  kosong (izin GraphQL-nya tidak dijelaskan RunPod), render tetap jalan.
- Job antre lama, RunPod bilang "100% max workers busy" tapi 0 worker jalan: worker release lama
  memegang slot. Di console endpoint, ubah max workers ke 0, simpan, lalu kembalikan ke 1.

## Catatan versi ini (22 Des 2026)

Versi pod lama (Community Cloud lewat SSH) diganti total. Yang dibuang: pod + SSH/SCP,
perburuan stok GPU dan katalog harga, probe NVENC, pre-warm (`/prewarm`), reaper pod
yatim, watchdog umur pod, unduhan `params.source_url` via yt-dlp, alias endpoint
transkripsi (`/`, `/audio/transcriptions`, `/transcriptions`). Antrean pakai file baru
`data/render.db`. File lama `data/queue.db` tidak dibaca dan aman dihapus setelah
versi ini jalan. Rincian ada di `docs/changelog/2026-12-22.md`.
