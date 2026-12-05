#!/bin/bash
# USANG (2026-12-06): jalur resmi image pod sekarang GitHub Actions
# (.github/workflows/build-pod-image.yml, GITHUB_TOKEN + package PUBLIC).
# Build image worker + push ke GHCR privat bila token `ghcr` sudah ada di aikeys.
# Token dibuat mas sendiri (write:packages + read:packages) dan disimpan via aikeys
# dengan nama `ghcr`. Nilai token tidak pernah dicetak.
set -e
cd "$(dirname "$0")/.."
IMAGE="ghcr.io/yogaad/render-gpu-worker:latest"

docker build -t render-gpu-worker:dev -t "$IMAGE" pod_image/

TOKEN=$(~/.local/bin/aikeys get ghcr 2>/dev/null || true)
if [ -z "$TOKEN" ]; then
  echo "STATUS: token ghcr belum ada di aikeys — build lokal selesai, push MENUNGGU token ghcr."
  exit 0
fi
echo "$TOKEN" | docker login ghcr.io -u yogaad --password-stdin
docker push "$IMAGE"
echo "STATUS: push selesai -> $IMAGE"
