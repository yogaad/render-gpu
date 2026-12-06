# Prewarm: biaya pod gagal-boot tercatat ke ledger — 2026-12-06 (Clockwerk)

## Celah

`_start_prewarm_session` membuang biaya pod pre-warm yang sempat hidup
lalu gagal boot (mis. SSH tak pernah siap, pod dibunuh batas keras):
`_start_session` menempelkan `pod_cost_usd`/`pod_lifetime_s` pada
pengecualian — pola yang sama dipakai `_fallback_pod_start` di jalur job —
tapi handler prewarm hanya mencatat `stock_wait_s` + pesan error.
Celah kelas yang sama dengan koreksi manual $0,0253 di jalur ASR
(job 9f959cf7fcc1/d05d9683b6d5).

Jalur lain sudah tertutup sebelum patch ini:
- batal-stok (pod tidak pernah ada) → $0, benar, tidak berubah.
- pod hangat yang yatim (tidak ada job dalam jendela idle) → biaya umur
  penuh tercatat lewat `_settle_prewarm_ledger(consumed=False)` di
  `_reconcile_session`.

## Perbaikan

`dispatcher/service.py` — handler `except` non-stok di
`_start_prewarm_session`: bila `pod_cost_usd > 0`, baris ledger prewarm
mendapat `cost_usd` + `pod_lifetime_s` + `cost_source="rate_x_lifetime_est"`
dan satu baris log biaya (`note="prewarm_boot_failed"`). Bila 0 (pod mati
sebelum ada umur tertagih), perilaku lama tidak berubah.

## Tes

`tests/test_prewarm_boot_cost.py` (2 tes): gagal-boot mencatat $0,0127 /
240 dtk / sumber rate_x_lifetime_est; batal-stok tetap $0. Suite penuh:
**57/57 lulus** (55 lama + 2 baru), tanpa pod sungguhan.
