#!/bin/sh
# Installs what the app needs (first start takes a minute), then runs it as your NAS user.
set -e
if ! command -v rclone >/dev/null 2>&1; then
  apt-get update -qq && apt-get install -y -qq --no-install-recommends rclone ca-certificates tzdata >/dev/null
fi
pip install --no-cache-dir -q --root-user-action=ignore -r /app/requirements.txt
mkdir -p /backups
chown "${PUID:-1000}:${PGID:-10}" /backups /config/rclone 2>/dev/null || true
exec setpriv --reuid="${PUID:-1000}" --regid="${PGID:-10}" --clear-groups \
  uvicorn main:app --host 0.0.0.0 --port 8080
