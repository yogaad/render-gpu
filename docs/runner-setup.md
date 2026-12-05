# Setup GitHub: repo, runner self-hosted, dan package GHCR

Dokumen ini untuk **mas** — langkah yang butuh akun GitHub mas tidak bisa
dikerjakan dari server. Urutannya: (1) buat repo, (2) push pertama,
(3) daftarkan runner, (4) set package GHCR publik sekali saja.

## 1. Buat repo kosong `yogaad/render-gpu` (wewenang mas)

Di github.com → **New repository**:

- Owner: `yogaad`, nama: `render-gpu`
- **Jangan** centang "Add a README file" / .gitignore / license (repo harus
  benar-benar kosong supaya push pertama tidak konflik).

## 2. Push pertama dari server

Setelah repo kosong ada, jalankan di server (atau minta Exort menjalankan):

```bash
cd ~/render-gpu
git remote add origin git@github.com:yogaad/render-gpu.git
git push -u origin develop
```

Branch `master` dibuat nanti dari `develop` setelah tes lulus (izin merge
sudah diberikan mas 2026-12-06, asal tes hijau dulu):

```bash
git checkout -b master
git push -u origin master
git checkout develop
```

## 3. Daftarkan runner self-hosted khusus render-gpu

Pola sama seperti runner ytclip-v2/orbquoted/stickclip-v2 yang sudah jalan di
server ini (`~/actions-runner-<app>`, jalan sebagai service).

### 3a. Ambil token registrasi (wewenang mas, berlaku 1 jam)

GitHub → repo `yogaad/render-gpu` → **Settings → Actions → Runners →
New self-hosted runner** → pilih **Linux / x64**.

Halaman itu menampilkan token registrasi dan perintah unduh versi runner
terbaru. Salin tokennya — **jangan kirim token lewat chat**; pakai langsung
di langkah 3b (atau berikan ke Exort lewat jalur aman yang disepakati).

### 3b. Instal di server

Unduh runner memakai perintah persis dari halaman GitHub di langkah 3a
(nama berkas berisi nomor versi, contoh pola:
`actions-runner-linux-x64-<versi>.tar.gz`):

```bash
mkdir -p ~/actions-runner-render-gpu
cd ~/actions-runner-render-gpu
# jalankan perintah curl + tar persis dari halaman GitHub (langkah 3a)
./config.sh --url https://github.com/yogaad/render-gpu \
  --token <TOKEN_REGISTRASI_DARI_GITHUB> \
  --name imeijistudio-render-gpu \
  --labels render-gpu \
  --unattended
sudo ./svc.sh install imeijistudio
sudo ./svc.sh start
sudo ./svc.sh status
```

Label yang wajib ada: **`render-gpu`** (label bawaan `self-hosted, Linux, X64`
otomatis). Workflow `deploy.yml` memakai `runs-on: [self-hosted, render-gpu]`.

### 3c. Verifikasi

- GitHub → repo → Settings → Actions → Runners: `imeijistudio-render-gpu`
  berstatus **Idle**.
- Merge/push ke `master` pertama akan memicu `deploy.yml`: build image
  dispatcher di server + `docker compose up -d` + cek
  `http://127.0.0.1:47210/health`.

## 4. Package GHCR publik (sekali saja, wewenang mas)

Workflow `build-pod-image.yml` push image pod ke
`ghcr.io/yogaad/render-gpu-worker` memakai `GITHUB_TOKEN` bawaan Actions.
Visibilitas package **tidak bisa** diubah oleh `GITHUB_TOKEN` (butuh hak admin
package), jadi setelah push pertama berhasil, set manual:

1. Buka https://github.com/users/yogaad/packages/container/render-gpu-worker/settings
2. **Danger Zone → Change visibility → Public** → ketik konfirmasi → simpan.

Setelah PUBLIC, pod RunPod bisa `docker pull` image tanpa kredensial apa pun,
dan token `ghcr` pribadi di aikeys **tidak jadi dipakai** (jalur resmi:
`GITHUB_TOKEN` + package publik).

## Ringkasan alur CI/CD

| Workflow | Trigger | Runner | Hasil |
|---|---|---|---|
| `build-pod-image.yml` | push `develop` menyentuh `pod_image/**`, atau manual | `ubuntu-latest` (GitHub) | image pod ter-push ke GHCR |
| `deploy.yml` | push/merge ke `master`, atau manual | `self-hosted, render-gpu` (server) | dispatcher di-build ulang + container restart + health check |
