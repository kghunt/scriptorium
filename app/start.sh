#!/bin/sh
# Installs what the app needs (first start takes a minute), then runs it as your NAS user.
set -e
PUID="${PUID:-1000}"
PGID="${PGID:-10}"

if ! command -v rclone >/dev/null 2>&1; then
  apt-get update -qq && apt-get install -y -qq --no-install-recommends rclone ca-certificates tzdata >/dev/null
fi
pip install --no-cache-dir -q --root-user-action=ignore -r /app/requirements.txt

mkdir -p /backups /project/meta /project/content

# Docker creates missing folders as root, which your user then can't write to.
# Hand anything owned by root back to your user (your own files are left alone).
for d in /project /backups /config/rclone; do
  find "$d" -user 0 -exec chown "$PUID:$PGID" {} + 2>/dev/null || true
done

# Check we can actually write, and explain if not.
for d in /project /project/meta /project/content /backups; do
  if ! setpriv --reuid="$PUID" --regid="$PGID" --clear-groups sh -c "touch '$d/.scriptorium_check' && rm -f '$d/.scriptorium_check'" 2>/dev/null; then
    echo "WARNING: user $PUID:$PGID cannot write to $d"
    echo "         Owner and permissions: $(stat -c '%u:%g %A' "$d")"
    echo "         Fix PUID/PGID in docker-compose, or set RUN_AS_ROOT: \"true\" to skip the user switch."
  fi
done

if [ "${RUN_AS_ROOT:-false}" = "true" ]; then
  exec uvicorn main:app --host 0.0.0.0 --port 8080
fi
exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups \
  uvicorn main:app --host 0.0.0.0 --port 8080
