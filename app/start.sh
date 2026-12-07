#!/bin/sh
# Installs what the app needs (first start takes a minute), then runs it as your NAS user.
set -e
PUID="${PUID:-1000}"
PGID="${PGID:-10}"

if ! command -v rclone >/dev/null 2>&1; then
  apt-get update -qq && apt-get install -y -qq --no-install-recommends rclone ca-certificates tzdata >/dev/null
fi
pip install --no-cache-dir -q --root-user-action=ignore -r /app/requirements.txt

mkdir -p /backups

# Docker creates missing folders as root, which your user then can't write to.
# Hand anything owned by root back to your user (your own files are left alone).
for d in /projects /project /backups /config/rclone; do
  [ -d "$d" ] || continue
  find "$d" -user 0 -exec chown "$PUID:$PGID" {} + 2>/dev/null || true
done

# If the chosen user can't write to the projects folder but someone other than root owns it,
# run as that owner instead (a common UGOS case: your account isn't user 1000).
PDIR="${PROJECTS_DIR:-/projects}"
[ -d "$PDIR" ] || PDIR=/project
if [ -d "$PDIR" ] && ! setpriv --reuid="$PUID" --regid="$PGID" --clear-groups sh -c "touch '$PDIR/.scriptorium_check' && rm -f '$PDIR/.scriptorium_check'" 2>/dev/null; then
  OWN_U=$(stat -c %u "$PDIR"); OWN_G=$(stat -c %g "$PDIR")
  if [ "$OWN_U" != "0" ] && setpriv --reuid="$OWN_U" --regid="$OWN_G" --clear-groups sh -c "touch '$PDIR/.scriptorium_check' && rm -f '$PDIR/.scriptorium_check'" 2>/dev/null; then
    echo "NOTE: user $PUID:$PGID can't write to $PDIR, so running as its owner $OWN_U:$OWN_G instead."
    echo "      To make this permanent, set PUID: \"$OWN_U\" and PGID: \"$OWN_G\" in docker-compose.yml."
    PUID=$OWN_U; PGID=$OWN_G
    for d in /backups /config/rclone; do [ -d "$d" ] && chown -R "$PUID:$PGID" "$d" 2>/dev/null || true; done
  fi
fi

# Check we can actually write, and explain if not.
for d in /projects /backups; do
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
