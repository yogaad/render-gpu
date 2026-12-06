# Endpoint batal job dispatcher — 2026-12-06 (Clockwerk)

Perintah mas 2026-12-06 19:23 (keputusan penutup #5): job ytclip yang
dibatalkan user TIDAK boleh meninggalkan job/pod yatim berbayar di
dispatcher render-gpu. Sisi ytclip (worker Rubick + API quas) sudah punya
alur batalnya; sisi dispatcher menyusul di sini.

## Kontrak

`POST /jobs/{job_id}/cancel` — auth token ASR yang sama (`_check_asr_key`)
+ identitas `x-app`; hanya aplikasi PEMILIK job yang boleh membatalkan
(x-app lain → 403; id tak dikenal → 404).

| Keadaan job | Hasil |
|---|---|
| `queued` | langsung `cancelled`, biaya 0, pod tidak pernah dinyalakan (200) |
| `preparing` | ditandai `cancel_requested`; run_loop menutupnya sebelum eksekusi (202) |
| `running` | ditandai + pod sesi aktif **diterminasi saat itu juga**; `_process` menutup job sebagai `cancelled` dengan akuntansi umur pod penuh yang sama seperti jalur selesai/gagal (202) |
| terminal (`done`/`failed`/`fallback`/`cancelled`) | tidak berubah, idempoten (200) |

Respons = `job_view` + field `cancel_action`:
`cancelled` | `cancelling` | `already_terminal`.

## Implementasi

- `dispatcher/db.py`: kolom migrasi `cancel_requested INTEGER DEFAULT 0`;
  status `cancelled` masuk kosakata status job.
- `dispatcher/service.py`: `request_cancel(job)`; `_process` melacak
  `_current_job_id`, memeriksa tanda batal sebelum/sesudah `run_job`
  (batal menang atas done maupun error), dan menutup job batal lewat
  cabang akuntansi yang sama (dedicated: umur penuh; shared: sesi
  dihentikan). `run_loop` menutup job `preparing` yang ditandai batal
  sebelum `_process`.
- `dispatcher/main.py`: endpoint + dokumentasi header modul.

## Tes

`tests/test_job_cancel.py` (5 tes): batal antre (tidak pernah diambil
run_loop), batal terminal idempoten, batal render berjalan (sesi palsu
yang menggantung → pod diterminasi → job `cancelled`, `pod_lifetime_s` +
`cost_usd` tercatat), endpoint 404/403/200 + idempoten lewat TestClient.
Suite penuh: **60/60 lulus** (55 lama + 5 baru), tanpa pod sungguhan.

## Catatan merge

Branch ini dari `origin/master`. Daftar migrasi kolom di `db.py` juga
disentuh branch `feat/clockwerk-secure-fallback` (menambah kolom `cloud`
di titik yang sama) — bila keduanya di-merge, resolusi konfliknya
sepele: pertahankan kedua kolom.
