# render-gpu — Dispatcher Render GPU (Fase 2)

Service lokal di server imeijistudio yang mengantre job ASR/render, menyalakan pod
RunPod Community (A5000 utama) hanya saat bahan job sudah siap di server, memproses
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
