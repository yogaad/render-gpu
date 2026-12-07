# Sinkron batas hari dispatcher ke WIB

- **Tanggal:** 2026-12-07
- **Pegawai:** Clockwerk (DevOps)
- **Branch:** `fix/clockwerk-batas-hari-wib` (basis master `dc68a01`)
- **Keputusan:** mas 2026-12-07 10:28 (#4) — samakan batas hari biaya + pre-warm ke hari WIB. Dieksekusi Clockwerk; merge hanya oleh Exort sesudah wex LULUS.

## Latar

Terkonfirmasi Clockwerk 2026-12-07 08:22 dari kode live `dc68a01` (temuan awal Rubick, analisis fallback dingin): dua penghitung harian dispatcher memakai batas hari berbeda.

- `spent_today_usd()` (`dispatcher/db.py`) memakai lantai hari UTC: `start = time.time() - (time.time() % 86400)` — reset 00:00 UTC = **07:00 WIB**. Dipakai pagar cap biaya (`MAX_DAY_USD = 0.50`) di `service.py`.
- `prewarm_stats()` memakai `wib_day()` (kalender WIB) — reset **00:00 WIB**.

Dampak: dalam satu hari WIB cap biaya bisa dibelanjakan 2x (00:00–07:00 WIB masuk hari UTC kemarin, 07:00–24:00 masuk hari UTC baru → s.d. $1,00/hari WIB), dan `/health` `spent_today_usd` menunjukkan $0,0 pukul 00:00–07:00 WIB padahal hari WIB sudah membelanjakan biaya (7 Des: $0,3499 sebelum roll UTC).

## Perubahan

`dispatcher/db.py` saja:

- Tambah `import calendar`.
- `spent_today_usd()`: `start = calendar.timegm(time.strptime(wib_day(), "%Y-%m-%d")) - 7 * 3600` — epoch tengah malam WIB hari ini (00:00 WIB = 17:00 UTC hari sebelumnya). Nama fungsi, tanda tangan, dan query tidak berubah; `prewarm_stats` dan `service.py` tidak disentuh.

Tes baru `tests/test_batas_hari_wib.py` (3 tes, pola delta terhadap DB tes bersama + fixture yang menghapus job sisipan sesudah tiap tes):

1. Job 01:00 WIB terhitung, 23:00 WIB kemarin tidak, 08:00 WIB terhitung (delta 0,15; kode lama 0,05).
2. Tepi tengah malam WIB: `finished_at = S-1` di luar, `= S` di dalam.
3. Konsistensi: hari `spent_today_usd` == hari `prewarm_stats()`/`wib_day()`.

## Bukti

- Suite penuh di branch: **79 passed** (76 basis + 3 baru).
- Diskriminasi: ketiga tes baru **GAGAL di master** (db.py di-stash), lulus di branch.
- Combo `test_batas_hari_wib + test_cost_accounting + test_prewarm`: 17 passed. (Versi awal tes tanpa pembersihan sisipan membuat 10 tes cap/prewarm gagal 429 — biaya sisipan menembus cap harian DB bersama; diperbaiki dengan fixture pembersih.)

## Claude Code

Sesuai aturan mas 2026-12-07 10:28: task dimulai dengan konsultasi Claude Code (sonnet, `c9`, tercatat di `~/exort/claude-code.log` 10:34). Claude memberi rencana + rumus implementasi yang dipakai di sini; sesi Claude tidak punya izin tulis berkas sehingga penulisan dilakukan Clockwerk. Dua penyesuaian saat review: (1) tes memakai cap waktu relatif terhadap tengah malam WIB berjalan (bukan monkeypatch `time.time`), (2) fixture wajib menghapus job sisipan karena DB tes dibagi satu sesi pytest.

Skill terkait: `~/exort/skills/clockwerk/batas-hari-wib.md`.
