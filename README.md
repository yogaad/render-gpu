# render-gpu — Dispatcher Render GPU (Fase 2)

Service lokal di server imeijistudio yang mengantre job ASR/render, menyalakan pod
RunPod Community (A5000 utama) hanya saat bahan job sudah siap di server, memproses
job secara berurutan dalam satu pod, lalu **langsung menerminasi pod begitu antrean
kosong**. Dokumentasi lengkap: `~/exort/dispatcher-fase2.md` (di VM Exort).

## Endpoint (127.0.0.1:47210 saja)

| Method | Path | Fungsi |
|---|---|---|
| GET | `/health` | status service + pengeluaran hari ini |
| POST | `/jobs` | kirim job `{app, kind: asr\|render, material_path\|params.source_url, params}` |
| GET | `/jobs/{id}` | status + hasil job |
| POST | `/v1/audio/transcriptions` | transkripsi **sinkron** kompatibel OpenAI (jalur ASR ytclip Tahap 1) |
| GET/POST | `/f/{token}` | tautan file sementara untuk pod (token acak, 1 jam, per job) |

## Jalan lokal (tes)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
RG_RUNPOD_BACKEND=mock RG_EXECUTOR=mock .venv/bin/pytest tests/ -q
```

## Produksi

```bash
cp config.env.example config.env
systemctl --user enable --now render-gpu.service
```

Cron pengaman pod yatim (tiap 15 menit) memanggil `scripts/reaper.py`.
Build/push image worker: `scripts/build-push.sh` (push menunggu token `ghcr` di aikeys).
