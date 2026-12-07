# render-gpu — Dispatcher Render GPU (Fase 2)

Service lokal di server imeijistudio yang mengantre job ASR/render, menyalakan pod
RunPod Community hanya saat bahan job sudah siap di server, memproses
job secara berurutan dalam satu pod, lalu **langsung menerminasi pod begitu antrean
kosong**. Dokumentasi lengkap: `~/exort/dispatcher-fase2.md` (di VM Exort).

## Endpoint (port 47210; di host hanya 127.0.0.1, di network Docker: render-gpu)

| Method | Path | Fungsi |
|---|---|---|
| GET | `/health` | status service + pengeluaran hari ini |
| POST | `/jobs` | kirim job `{app, kind: asr\|render, material_path\|params.source_url, params}` |
| GET | `/jobs/{id}` | status + hasil job |
| POST | `/v1/audio/transcriptions` | transkripsi **sinkron** kompatibel OpenAI (jalur ASR ytclip Tahap 1) |
| GET/POST | `/f/{token}` | tautan file sementara untuk pod (token acak, 1 jam, per job) |

## Kebijakan GPU & stok (mas 2026-12-06 12:51)

KHUSUS Community Cloud (Secure tidak dipakai). Daftar kandidat dibangun dari
katalog RunPod saat runtime (`dispatcher/catalog.py`), termurah dulu, harga
Community <= $0,30/jam (harga tak terbaca = tipe disingkirkan):

- `asr`: GPU Community APA PUN dengan VRAM >= 16 GB, TANPA syarat NVENC.
- `render`: hanya model NVENC terverifikasi (A5000/A4000/A4500/RTX 4000 Ada/
  RTX 4080/RTX 4080 SUPER — 4080-an ditambahkan mas 2026-12-06 13:33)
  + probe NVENC wajib di pod; RTX 3090 tetap dilarang untuk render.
  Host yang gagal probe DITANDAI persisten (kv `bad_hosts`) dan dilewati
  perburuan berikutnya tanpa probe ulang.

Batas tunggu stok 90 detik per job (`RG_STOCK_BUDGET_SECONDS`): lewat ->
job `fallback` beralasan `fallback: stok` (render -> CPU, asr -> Groq).
KHUSUS render ada BATAS KERAS 150 detik sejak job masuk
(`RG_RENDER_STOCK_HARD_SECONDS`): pod yang masih boot saat batas lewat
diterminasi dan biayanya tetap dicatat ke job.
Pre-warm pengecualian: 300 detik (`RG_PREWARM_STOCK_BUDGET_SECONDS`), lewat
-> batal-stok (tanpa cap boot, tanpa cooldown). Waktu tunggu stok tercatat
per job di kolom `stock_wait_s` queue.db — query laporan: ~/exort/dispatcher-stok.md.

Jenis job (model resmi mas 2026-12-06; `proses` sudah pensiun): `asr` = bahan
file AUDIO saja, pod hanya Whisper (juga jalur endpoint sinkron di atas);
`render` = pod BARU per job, bahan potongan HQ + koordinat crop dari server
(trim -> crop -> subtitle -> NVENC; pod tidak deteksi wajah). Preview BUKAN
urusan pod: server mengunduh video 480p langsung, tanpa encode.

## Jalan lokal (tes)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
RG_RUNPOD_BACKEND=mock RG_EXECUTOR=mock .venv/bin/pytest tests/ -q
```

## Produksi (Docker — koreksi arsitektur mas 2026-12-06)

Dispatcher jalan sebagai service Docker satu network dengan worker ytclip
(`ytclip-v2_default`); systemd user service DIBATALKAN. Kunci RunPod masuk lewat
env file di luar repo: `~/.config/render-gpu/dispatcher.env` (chmod 600).

```bash
sudo docker compose up -d --build
curl http://127.0.0.1:47210/health
```

Worker ytclip (saat aktivasi Tahap 1, perlu izin mas):
`GPU_ASR_URL=http://render-gpu:47210/v1/audio/transcriptions`.

Cron pengaman pod yatim (tiap 15 menit) memanggil `scripts/reaper.py`.
Build/push image worker pod: `scripts/build-push.sh` (push menunggu token `ghcr` di aikeys).

<!-- tes gerbang slot CI: commit remeh kedua, 2026-12-06 14:19:21 WIB -->
