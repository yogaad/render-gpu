# Fallback Secure Cloud dispatcher + batas ASR 55 dtk (mas 15:05/15:07/15:31)

## Keputusan mas
- Stok Community berulang kosong -> job ASR dingin membuang ~55-60 dtk lalu
  jatuh ke Groq. Secure Cloud jadi fallback TERAKHIR di dispatcher.
- asrEngine=gpu hanya dinyalakan sesudah Secure live + wex LULUS.
- Batas keras ASR 60 -> 55 dtk (wex GAGAL atas 60: terukur 63-66 dtk di klien).

## Rancangan (branch feat/clockwerk-secure-fallback, dari master)
- Saklar RG_SECURE_FALLBACK_ENABLED bawaan 0. Bila aktif, daftar buruan =
  seluruh kandidat Community (aturan lama) lalu kandidat Secure di ekor.
- Secure: jenis GPU sama/setara (ASR VRAM >= 16 GB; render hanya model
  NVENC terverifikasi + probe tetap wajib), harga Secure <= $0,50/jam
  (RG_SECURE_MAX_PRICE_USD). Katalog GraphQL kini membaca securePrice;
  snapshot statis TIDAK mengarang harga Secure (kolam Secure kosong).
- Cap tetap: $0,30/job, cap harian env, umur-penuh pod, batas keras yang
  ada (ASR 55, render 120, pre-warm 300) tidak berubah.
- wait_ssh upaya Community dibatasi 45 dtk bila Secure aktif
  (RG_SECURE_COMMUNITY_SSH_CAP_SECONDS): pod Community yang menggantung
  (bukti lapangan 15:13: pod A4500 tercipta lalu hilang, wait_ssh membakar
  150 dtk) tidak boleh menghabiskan jendela sebelum Secure dicoba.
- Ledger: kolom jobs.cloud + field cloud di log biaya mencatat asal pod
  pemenang (COMMUNITY/SECURE) untuk laporan biaya.
- Batas ASR: RG_ASR_STOCK_HARD_SECONDS bawaan 60 -> 55 + tes pengunci.

## Tes
- Suite penuh: 65 passed (termasuk 7 tes Secure baru + tes default 55).
- Bukti live (instans uji port 47211, saklar 1): job dingin pertama
  6c70111510f7 fallback — akar: pod Community menggantung (di atas);
  sesudah perbaikan cap 45 dtk, bukti live diulang pada giliran antrean
  tes berat #3 / verifikasi wex.

## Catatan utang terkait
- Koreksi ledger manual 2 job gagal-boot 14:18/14:23: 240 dtk x $0,19 =
  $0,0127/job (total $0,0253), cost_source penanda koreksi — ditulis
  sesudah merge, didokumentasikan di laporan rekonsiliasi 15:31.
- Celah lama: biaya pod gagal-boot di jalur PRE-WARM belum tercatat di
  ledger (kelas sama, jalur ASR sudah tertutup) — tindak lanjut terpisah.
