# Info versi asli-dari-CI — render-gpu (dispatcher)

Perintah mas 2026-12-06 14:07 (+ tambahan commit_url dari Tinker 14:15).
Bagian Exort: CI + backend. Tampilan = Tinker.

## Kontrak
/health dispatcher menambah field:
- `version` — hash commit master pendek dari origin saat deploy
- `deployed_at` — waktu deploy, ISO 8601 offset +07:00 (WIB)
- `commit_message` — pesan commit lengkap
- `commit_url` — URL commit GitHub (hash bisa diklik di UI)

Nilai HANYA dari CI: deploy.yml (langkah "Catat info versi dari CI")
menulis APP_VERSION/APP_COMMIT_URL/APP_COMMIT_MESSAGE/APP_DEPLOYED_AT
ke $GITHUB_ENV dari `git log origin/master -1` pada run deploy yang sama,
lalu docker-compose meneruskannya sebagai env container. Di luar CI env
kosong → config None → /health menampilkan null. Tidak ada nilai
tulis-tangan di kode.

## Perubahan
- dispatcher/config.py: APP_VERSION/APP_COMMIT_URL/APP_COMMIT_MESSAGE/APP_DEPLOYED_AT dari env.
- dispatcher/main.py: /health memuat 4 field baru.
- docker-compose.yml: environment APP_* diteruskan (${APP_*:-}).
- .github/workflows/deploy.yml: langkah pencatat versi sesudah "Ambil kode" (di luar flock, nilai dari commit yang ter-deploy).
- tests/test_version_info.py: null tanpa env CI; nilai tampil bila env diset. Suite penuh 55/55.

## Verifikasi produksi
Sesudah deploy: `curl 127.0.0.1:47210/health` → version == `git log origin/master -1 --format=%h`.

## Catatan sudo (penting)
Langkah build/up memakai `sudo docker compose ...`; sudo membuang env
shell (env_reset) sehingga APP_* dari $GITHUB_ENV TIDAK sampai ke
compose. Karena itu kedua perintah memakai
`sudo --preserve-env=APP_VERSION,APP_COMMIT_URL,APP_COMMIT_MESSAGE,APP_DEPLOYED_AT`
(terverifikasi di server: tanpa preserve var hilang, dengan preserve
lolos). Deploy pertama fitur ini (1dc2188) terlanjur jalan tanpa
preserve -> field tampil null sampai deploy perbaikan ini live.
