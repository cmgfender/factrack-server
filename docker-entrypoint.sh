#!/bin/sh
# Run as PUID:PGID (Unraid's nobody:users, 99:100, by default) instead of root, so the trivia files written next to
# your videos and the settings folder belong to the same user as the rest of your shares. PUID=0 keeps root.
# UMASK (optional, such as 000 or 002) sets the permissions of the files it writes, as in other Unraid containers.
set -e
PUID="${PUID:-99}"
PGID="${PGID:-100}"
case "$PUID$PGID" in
  ''|*[!0-9]*)
    echo "ERROR: PUID and PGID must be numbers (got PUID=$PUID PGID=$PGID). On Unraid they are 99 and 100." >&2
    exit 78 ;;
esac
if [ -n "$UMASK" ]; then
  case "$UMASK" in
    [0-7][0-7][0-7]|[0-7][0-7][0-7][0-7]) umask "$UMASK" ;;
    *) echo "WARNING: UMASK=$UMASK isn't a number like 022 or 002, so it's ignored." >&2 ;;
  esac
fi
if [ "$(id -u)" = "0" ] && [ "$PUID" != "0" ]; then
  # Earlier versions ran as root: hand the settings folder over (it's small).
  chown -R "$PUID:$PGID" "${FACTRACK_CONFIG:-/config}" 2>/dev/null || true
  export HOME="${FACTRACK_CONFIG:-/config}"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
