#!/usr/bin/env bash
# Pasang nginx + sertifikat TLS untuk rungpu.imeijistudio.org di server imeijistudio. Sekali jalan:
#   cd ~/render-gpu && bash deploy/setup-rungpu.sh
# Aman untuk config lain:
# - berhenti kalau ada config nginx lain yang sudah memakai server_name rungpu
# - file kita hanya dipasang kalau belum ada (certbot mengubahnya setelah ini)
# - kalau `nginx -t` gagal, file kita dilepas lagi dan nginx tidak di-reload
# certbot memakai akun Let's Encrypt yang sudah ada di server; kalau belum ada akun,
# certbot akan bertanya email dan persetujuan syarat Let's Encrypt (dijawab sendiri).
set -euo pipefail
DOMAIN=rungpu.imeijistudio.org
cd "$(dirname "$0")/.."

ip=$(getent hosts "$DOMAIN" | awk '{print $1}' | head -1)
[ -n "$ip" ] || { echo "GAGAL: DNS $DOMAIN belum ada"; exit 1; }
echo "DNS $DOMAIN -> $ip"
if ! ip -4 addr | grep -q "inet $ip/" && [ "$(curl -fsS --max-time 5 https://api.ipify.org || true)" != "$ip" ]; then
  echo "GAGAL: $DOMAIN tidak menunjuk ke server ini (cek DNS only, bukan proxy Cloudflare)"; exit 1
fi

if [ -d /etc/nginx/sites-available ]; then
  AV=/etc/nginx/sites-available/rungpu; EN=/etc/nginx/sites-enabled/rungpu
else
  AV=/etc/nginx/conf.d/rungpu.conf; EN=
fi
lain=$(sudo grep -rlE "server_name[^;]*\b${DOMAIN//./\\.}\b" /etc/nginx/ 2>/dev/null | grep -vx -e "$AV" ${EN:+-e "$EN"} || true)
[ -z "$lain" ] || { echo "GAGAL: $DOMAIN sudah dipakai config lain: $lain"; exit 1; }
if sudo test -e "$AV"; then echo "$AV sudah ada, tidak ditimpa"; else sudo cp deploy/nginx-rungpu.conf "$AV"; echo "dipasang: $AV"; fi
if [ -n "$EN" ] && ! sudo test -e "$EN"; then sudo ln -s "$AV" "$EN"; fi
if ! sudo nginx -t; then
  echo "GAGAL: nginx -t, config rungpu dilepas lagi"
  if [ -n "$EN" ]; then sudo rm -f "$EN"; else sudo mv "$AV" "$AV.gagal"; fi
  exit 1
fi
sudo systemctl reload nginx

if sudo test -d "/etc/letsencrypt/live/$DOMAIN"; then
  echo "sertifikat sudah ada"
else
  sudo certbot --nginx -d "$DOMAIN" --redirect --keep-until-expiring
fi
sudo nginx -t && sudo systemctl reload nginx
sleep 2
curl -fsS "https://$DOMAIN/health"; echo
