#!/bin/sh
# Run as PUID:PGID (Unraid's nobody:users, 99:100, by default) instead of root, so the trivia files written next to
# your videos and the settings folder belong to the same user as the rest of your shares. PUID=0 keeps root.
set -e
PUID="${PUID:-99}"
PGID="${PGID:-100}"
if [ "$(id -u)" = "0" ] && [ "$PUID" != "0" ]; then
  # Earlier versions ran as root: hand the settings folder over (it's small).
  chown -R "$PUID:$PGID" "${FACTRACK_CONFIG:-/config}" 2>/dev/null || true
  export HOME="${FACTRACK_CONFIG:-/config}"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
