# ASR gagal cepat: batas keras 60 dtk + akar 502 produksi (2026-12-06 14:30)

Perintah mas 2026-12-06 14:30, sesudah quas menerima 502 kosong ±4,5 menit
saat ASR GPU produksi (asrEngine=gpu live 14:21).

## Langkah 0 — produksi dilindungi dulu
Setting ytclip `asrEngine` dikembalikan ke `groq` lewat API resmi
(login admin → PUT /api/settings), terverifikasi GET = `groq` pukul 14:31
WIB, SEBELUM investigasi dimulai. Nilai kredensial tidak pernah ditampilkan.

## Langkah 1 — akar 502 (bukti ledger + log dispatcher)
Dua job ASR sinkron ytclip berakhir `fallback`:
- `9f959cf7fcc1` 14:18:12 → 14:22:24 (251,3 dtk)
- `d05d9683b6d5` 14:23:47 → 14:28:02 (252,7 dtk)

Urutan kejadian per job (log container render-gpu):
1. Create A5000 → RunPod 400 "no longer any instances available".
2. Create A4000 → RunPod 400 yang sama. Stok Community menipis.
3. Create A4500 → BERHASIL, tapi pod tidak pernah siap SSH. Untuk job ASR
   `wait_ssh` memakai timeout 240 dtk yang secara desain TIDAK dipotong
   budget stok 90 dtk (hanya render yang punya batas keras 120 dtk) —
   jadi satu pod macet membakar 240 dtk penuh, baru diterminasi.
4. Kandidat habis → GPU_STOCK_EXHAUSTED → job `fallback` → endpoint
   sinkron membalas HTTP 502 tanpa hasil transkrip (main.py:302) —
   dari sisi klien terbaca sebagai "502 kosong".

Bukan OOM, bukan crash Whisper, bukan timeout unggah: pod tidak pernah
sampai tahap kerja sama sekali. Percobaan ketiga 14:28:23 berhasil di
A4500 (SSH siap 32,2 dtk, job done $0,0050).

Biaya: kedua baris job mencatat cost_usd 0,0 / pod_lifetime_s 0 /
pod_id kosong — TIDAK tercatat, padahal kedua pod A4500 nyata hidup
±4 menit dan RunPod menagih umur pod penuh (estimasi ±$0,0127/pod,
±$0,025 total pada tarif $0,19/jam). Celah akuntansi: sesi yang gagal
saat start tidak pernah menempel ke job, dan jalur fallback-stok biasa
membuang biaya pod gagal-boot (jalur batas keras render sudah mencatatnya).
Koroborasi: saldo RunPod turun $0,0668 sejak 12:46 vs ±$0,039 yang
tercatat dari job sukses sesudahnya.

## Langkah 2 — perbaikan (gagal harus cepat)
Pola batas keras render digeneralisasi ke ASR:
- `dispatcher/config.py`: `ASR_STOCK_HARD_SECONDS` (env
  `RG_ASR_STOCK_HARD_SECONDS`, bawaan **60**).
- `dispatcher/service.py` `_process`: jalur ASR memanggil
  `_start_session(job, hard_deadline=created_at + ASR_STOCK_HARD_SECONDS)`.
  Akibatnya timeout SSH dibatasi sisa waktu s/d batas; pod yang diam/error
  di-terminate terkonfirmasi paling lambat pada batasnya; job langsung
  `fallback: stok` (endpoint sinkron → 502 cepat → klien pindah ke
  Groq/lokal); biaya pod gagal-boot tercatat ke ledger job lewat
  `_HardDeadlineError.pod_cost_usd` (celah akuntansi di atas tertutup
  untuk jalur ini). Pesan error digeneralisasi: "batas keras <kind>
  <limit> dtk".
- Pre-warm TIDAK berubah (budget 300 dtk, jalur terpisah). Render TIDAK
  berubah (120 dtk).

Tes baru `tests/test_asr_fast_fail.py` (client/sesi palsu, tanpa pod
sungguhan): pod macet → job fallback pada batasnya, pod di-terminate,
cost_usd > 0 tercatat, stock_wait_s < 60; pod sehat → sesi ASR tetap
menyala normal; bawaan config = 60. Suite penuh: 58/58 lulus.

## Langkah 3 — putusan
asrEngine JANGAN dinyalakan kembali ke gpu hanya atas dasar perbaikan
kode: menunggu bukti ujung-ke-ujung live (job sabotase + job normal)
sesudah deploy, lalu keputusan mas.
