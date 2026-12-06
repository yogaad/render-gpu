# Batch render = 1 sesi pod (dispatcher) — Clockwerk, 2026-12-06

Spesifikasi: `~/exort/rubick-batch-sesi.md` (Rubick) + skrip uji
`~/exort/uji-batch-sesi.py`. Persetujuan Exort: picuan 22:52 (batch prioritas
karena menahan Rubick). Sisi klien (Rubick) selesai: worker kirim header
`x-batch-id` + `params.batch_id`, branch `feat/rubick-batch-sesi` (2e2c55e).

## Perubahan (branch `feat/clockwerk-batch-sesi`, dari master GitHub 6871bc2)

1. **Terima & simpan batch_id** — `main.py create_job`: header `x-batch-id`
   menang, lalu `params.batch_id`; validasi string tak-kosong maks 64 (400 bila
   tidak valid). `db.py`: migrasi kolom `batch_id TEXT` di jobs + `new_job(...,
   batch_id=None)` + helper `batch_has_active(batch_id, app)`. `GET /jobs/:id`
   mengembalikan `batch_id` otomatis lewat `job_view` (x-app tetap wajib,
   batch tidak boleh campur app).
2. **Sesi bersama untuk render batch** — `service.py _process`: `dedicated =
   kind == "render" and not batch_id`. Render ber-batch_id memakai jalur sesi
   bersama seperti ASR (boot lewat `_start_session` tanpa dedicated; karena
   kind=render, aturan stok NVENC + probe tetap berlaku). Render tanpa batch
   TIDAK berubah: tetap pod khusus yang diterminasi sesudah job.
3. **Jaminan NVENC** — bila sesi bersama yang ada diboot untuk ASR
   (`nvenc` belum ter-probe), batch render menghentikannya lalu boot sesi baru
   yang terverifikasi NVENC.
4. **Idle grace 25 dtk** — `config.py`: `RG_SESSION_IDLE_GRACE_SECONDS`
   (bawaan 25). `run_loop` saat antrean kosong: bila `_batch_grace_active`
   (batch masih punya job aktif, atau job terakhir batch < 25 dtk lalu),
   sesi DITAHAN, bukan diterminasi. Batas keras boot sesi bersama untuk
   render batch memakai `RENDER_STOCK_HARD_SECONDS`, bukan ASR.
5. **Baris session di ledger** — `_reconcile_session` kini menulis
   `"type": "session"` (SEBELUMNYA TIDAK ADA baris ledger yang membawa kunci
   `type` — skrip uji Rubick memfilter `row["type"] == "session"`, jadi tanpa
   ini tesnya tidak akan pernah menemukan baris session) + `"batch_id"` +
   `"jobs": list(s.served)`.

## Tes

`tests/test_batch_session.py` 5/5 (mock, tanpa pod/biaya):
- header/params/batch_id disimpan + header menang + invalid 400;
- 3 job render 1 batch -> 1 pod_id, `served` = ketiganya, `_stop_session`
  menulis TEPAT 1 baris `type=session` dengan batch_id + jobs sama;
- grace menahan sesi (aktif sesudah selesai + saat job batch antre; lepas
  sesudah 30 dtk tanpa job aktif);
- sesi ASR tanpa NVENC diganti sebelum batch render;
- render tanpa batch tetap dedicated (`_session` None sesudah job).
Suite penuh: **63/63** (58 basis master + 5 baru).

## Catatan merge (penting)

- Branch ini berbasis master MURNI 6871bc2 — TIDAK memuat perbaikan cancel
  `088aeb7` (`_current_session` di `_process`). Kedua branch menyentuh
  `_process` di tempat berdekatan: siapa pun yang merge kedua, yang lain
  WAJIB rebase + uji ulang. Urutan merge diserahkan ke Exort.
- Batasan diketahui: cancel job di tengah batch mematikan sesi bersama
  (perilaku cancel 088aeb7) — batch itu lalu lanjut di sesi baru; kriteria
  "tepat 1 session line" gagal untuk batch yang dibatalkan sebagian. Di luar
  skrip uji (tidak ada cancel di dalamnya); bila mas minta, ditangani terpisah.
- Uji penerimaan pod sungguhan = `~/exort/uji-batch-sesi.py` (3 klip, 1 batch)
  — dijalankan wex sesudah merge, biaya dalam cap harian $0,50.
