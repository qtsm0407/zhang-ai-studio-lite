#!/usr/bin/env bash
set -euo pipefail
name=studio-office
if ! docker container inspect "$name" >/dev/null 2>&1; then
  docker run --detach --name "$name" --restart unless-stopped \
    --publish 127.0.0.1:3001:3000 gotenberg/gotenberg:8 \
    gotenberg --api-timeout=180s --chromium-disable-routes=true \
    --libreoffice-deny-private-ips=true --libreoffice-deny-public-ips=true
else
  docker start "$name"
fi
curl --retry 15 --retry-delay 2 --retry-all-errors --max-time 5 -fsS http://127.0.0.1:3001/health
