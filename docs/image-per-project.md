# Image per project (ramping)

Tujuan: cold start RunPod singkat. Tiap project punya image sendiri yang hanya berisi yang ia
pakai, dan endpoint RunPod sendiri yang memakai image itu. Dispatcher memilih endpoint dari
`RG_ENDPOINTS` (`app=endpoint_id,...`); project yang tidak tercantum memakai `RG_ENDPOINT_ID`.

## Ukuran image umum sekarang (release #7, `render-gpu-serverless:9ab3232`)

636 MB terkompresi (yang ditarik RunPod), 13 lapisan:

| Lapisan | Terkompresi |
|---|---|
| Chromium + font + git/curl (apt) | 304 MB |
| ffmpeg/ffprobe statis BtbN | 143 MB |
| Pillow + numpy + OpenCV + runpod (pip) | 95 MB |
| Node 22 | 45 MB |
| Python 3.12 slim (dasar) | ±45 MB |

## Kontrak image project

```dockerfile
FROM ghcr.io/yogaad/render-gpu-base:<sha>   # Python 3.12 slim + runpod + ffmpeg + handler, ±200 MB
# tambahkan HANYA yang dipakai project, contoh:
RUN pip install --no-cache-dir pillow==11.3.0 numpy==2.2.6
# Chromium/Node hanya untuk project Remotion/HyperFrames
```

- Jangan ganti `CMD` dan jangan hapus `/worker/handler.py`: handler yang menarik bundel,
  menjalankan `command`, dan mengunggah `outputs`.
- Data berat (video sumber, aset besar, model) jangan dibake. Kirim di bundel job, atau unduh di
  perintah job hanya saat dibutuhkan.
- Pakai tag sha di endpoint, bukan `latest`.
- Perintah render di cloud dan lokal harus sama (`docker run <image project> ...`).

## Rencana per project

| Project | Image | Isi | Pemegang |
|---|---|---|---|
| story-ai | `render-gpu-story-ai` (repo ini, `images/story-ai`) | base + Pillow + numpy + font emoji, ±235 MB | render-gpu |
| orbquoted | `render-gpu-orbquoted` | base + Pillow + numpy + OpenCV headless, ±300 MB | Wex |
| mystery-story | `render-gpu-mystery` | base + Node + Chromium + hyperframes 0.10.41, ±550 MB | Wex |
| affiliate-engine | `render-gpu-affiliate` | base + Node + Chromium + hyperframes 0.10.8 + gsap, ±550 MB | Exort |
| samurai3d | `render-gpu-samurai3d` | base + apa yang render-nya butuh (cek dulu) | Quas |

Angka ±MB adalah perkiraan dari lapisan image sekarang, belum diukur dari build nyata.

## Menyalakan

1. Build image (Actions `build-worker-image`, opsi `slim`), package GHCR dibuat public.
2. Buat endpoint RunPod per project dengan image project itu (setting sama: min 0, max 1).
3. Isi `RG_ENDPOINTS=story-ai=<id>,orbquoted=<id>,...` di `dispatcher.env`, lalu
   `sudo docker compose up -d --force-recreate render-gpu`.

## Endpoint CPU orbquoted (23 Des 2026)

Render orbquoted dan story-ai digambar di CPU (Python + libx264), GPU tidak terpakai. Endpoint
Serverless CPU `render-cpu-orbquoted` (ID `1quht568uavsln`) dibuat atas izin pemilik:
CPU 5 GHz General Purpose 8 vCPU / 32 GB ($0.0001222/detik, ±$0.44/jam), min 0 / max 1 worker,
idle 5 detik, FlashBoot nyala, disk 20 GB, image release #7 (`9ab3232`). Endpoint GPU
`render-gpu` tidak diubah.

Aktifkan di server: `RG_CPU_ENDPOINTS=orbquoted=1quht568uavsln,mystery-story=ait01zf1cypgon,affiliate-engine=l5o2r1pg3yvy2t,affiliate=l5o2r1pg3yvy2t` di `dispatcher.env`, lalu
`sudo docker compose up -d --force-recreate render-gpu`. Di dashboard, kolom **Mesin** tiap
project punya saklar GPU / CPU only (terkunci password admin). Project yang punya endpoint
CPU mulai di CPU only; project tanpa endpoint CPU selalu ke GPU dan saklarnya abu-abu.

Catatan: image release #7 belum memuat opencv, jadi `jalankan.sh` orbquoted memasang
numpy/pillow/opencv tiap job. Image dari master terbaru (commit 355d22f) sudah membake
ketiganya; begitu image itu dibangun, langkah pip itu hilang.

## Endpoint CPU mystery-story dan affiliate-engine (23 Des 2026)

Dibuat atas izin pemilik ("8 vcpu aja"), setelan sama dengan orbquoted: CPU 5 GHz General Purpose
8 vCPU / 32 GB, min 0 / max 1 worker, idle 5 detik, FlashBoot, disk 20 GB.

| Project | Endpoint | ID | Image |
|---|---|---|---|
| orbquoted | `render-cpu-orbquoted` | `1quht568uavsln` | `ghcr.io/yogaad/orbquoted-render:d6b602d` |
| mystery-story | `render-cpu-mystery` | `ait01zf1cypgon` | `ghcr.io/yogaad/mystery-story-render:36257f4f92bc` |
| affiliate-engine | `render-cpu-affiliate` | `l5o2r1pg3yvy2t` | `ghcr.io/yogaad/render-affiliate:7f3749f` |

Ketiga image slim sudah public di GHCR dan dipasang lewat **Manage → New release** (23 Des 2026,
17.05 WIB). Handler worker render-gpu ada di ketiganya (job bundle jalan dan hasilnya keluar).
Untuk ganti versi image, ulangi New release dengan tag baru. RunPod tidak punya ukuran 10 atau 12 vCPU.
