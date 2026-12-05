#!/bin/bash
# Watchdog DI DALAM pod (keputusan mas, 2026-12-06): pod membunuh dirinya
# sendiri lewat API RunPod bila umurnya mencapai RG_POD_MAX_SECONDS
# (bawaan 900 dtk = 15 menit, sama dengan batas yang ditegakkan dispatcher).
#
# Ini lapis kedua batas umur pod: lapis pertama adalah dispatcher yang
# membatasi budget job + men-terminate paksa. Watchdog memastikan pod YATIM
# pun mati walau dispatcher crash / server mati.
#
# - Pod id: env RUNPOD_POD_ID (disuntik RunPod secara native ke setiap pod),
#   fallback RG_POD_ID.
# - API key: env RUNPOD_API_KEY, diteruskan dispatcher KHUSUS sesi pod ini
#   saat pod dibuat (tidak dibake ke image, tidak ditulis ke log).
# - Tanpa keduanya watchdog nonaktif (keluar diam-diam) — mis. pod dibuat
#   manual di luar dispatcher.
LIMIT="${RG_POD_MAX_SECONDS:-900}"
POD_ID="${RUNPOD_POD_ID:-${RG_POD_ID:-}}"

if [ -z "$POD_ID" ] || [ -z "$RUNPOD_API_KEY" ]; then
  echo "watchdog: nonaktif (POD_ID/RUNPOD_API_KEY tidak tersedia)"
  exit 0
fi

echo "watchdog: pod $POD_ID akan di-DELETE sendiri setelah ${LIMIT}s bila masih hidup"
sleep "$LIMIT"

for i in 1 2 3; do
  code=$(curl -s -o /dev/null -w "%{http_code}" -X DELETE \
    "https://api.runpod.io/v2/pods/$POD_ID" \
    -H "Authorization: Bearer $RUNPOD_API_KEY" || echo "000")
  echo "watchdog: DELETE pod $POD_ID -> HTTP $code (percobaan $i)"
  case "$code" in
    2*|404) exit 0 ;;
  esac
  sleep 10
done
echo "watchdog: DELETE gagal setelah 3 percobaan — reaper dispatcher adalah pengaman terakhir"
exit 1
