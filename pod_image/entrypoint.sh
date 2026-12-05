#!/bin/bash
# Entrypoint pod: pasang PUBLIC_KEY (disuntik RunPod) untuk SSH dispatcher, lalu sshd di depan.
set -e
if [ -n "$PUBLIC_KEY" ]; then
  echo "$PUBLIC_KEY" > /root/.ssh/authorized_keys
  chmod 600 /root/.ssh/authorized_keys
fi
exec /usr/sbin/sshd -D -e
