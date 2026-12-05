#!/bin/bash
# Entrypoint pod: pasang PUBLIC_KEY (disuntik RunPod) untuk SSH dispatcher,
# nyalakan watchdog batas umur, lalu sshd di depan.
set -e
if [ -n "$PUBLIC_KEY" ]; then
  echo "$PUBLIC_KEY" > /root/.ssh/authorized_keys
  chmod 600 /root/.ssh/authorized_keys
fi
# Watchdog batas umur pod 15 menit (men-DELETE pod sendiri lewat API RunPod
# bila batas tercapai; pengaman pod yatim walau dispatcher crash). Berjalan
# di latar; nonaktif sendiri bila RUNPOD_API_KEY tidak diteruskan sesi ini.
if [ -x /opt/worker/watchdog.sh ]; then
  nohup /opt/worker/watchdog.sh >/var/log/watchdog.log 2>&1 &
fi
exec /usr/sbin/sshd -D -e
