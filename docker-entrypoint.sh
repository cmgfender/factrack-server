#!/bin/sh
# Run as PUID:PGID (Unraid's nobody:users, 99:100, by default) instead of root, so the trivia files written next to
# your videos and the settings folder belong to the same user as the rest of your shares. PUID=0 keeps root.
# UMASK (optional, such as 000 or 002) sets the permissions of the files it writes, as in other Unraid containers.
set -e
PUID=$(echo ${PUID:-99})  # (without the spaces a pasted number brings along)
PGID=$(echo ${PGID:-100})
PUID="${PUID:-99}"
PGID="${PGID:-100}"
for id in "$PUID" "$PGID"; do
  case "$id" in
    *[!0-9]*|???????????*)
      echo "ERROR: PUID and PGID must be numbers (got PUID=$PUID PGID=$PGID). On Unraid they are 99 and 100." >&2
      exit 78 ;;
  esac
done
if [ -n "$UMASK" ]; then
  case "$UMASK" in
    [0-7][0-7][0-7]|[0-7][0-7][0-7][0-7]) umask "$UMASK" ;;
    *) echo "WARNING: UMASK=$UMASK isn't a number like 022 or 002, so it's ignored." >&2 ;;
  esac
fi
case "$TZ" in
  */*) [ -e "/usr/share/zoneinfo/${TZ#:}" ] ||
    echo "WARNING: TZ=$TZ isn't a time zone, so the scheduled check goes by UTC. Use a name like America/New_York." >&2 ;;
esac
if [ "$(id -u)" = "0" ] && [ "$PUID" != "0" ]; then
  if ! setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --inh-caps=-all --no-new-privs true 2>/dev/null; then
    echo "ERROR: This container isn't allowed to switch to user $PUID, group $PGID (it was started with --cap-drop or" \
      "another limit). Add --cap-add CHOWN --cap-add SETUID --cap-add SETGID, or start it with --user $PUID:$PGID and" \
      "give the settings folder to that user yourself." >&2
    exit 78
  fi
  # Earlier versions ran as root, and a file put here by hand may be anyone's: hand over only those. (A big library has
  # thousands of files here, and chown -R writes to every one at every start.)
  # Folders that aren't Factrack's are left alone: with all of appdata picked as Config, every other app's files changed
  # owner, and databases refuse to start after that. A folder Factrack starts to use here belongs in this list.
  config="${FACTRACK_CONFIG:-/config}"
  config="${config%/}"
  find "$config" -type d -path "$config/*" ! -path "$config/*/*" ! -name tracks ! -name cache ! -name sidecars \
    ! -name logs ! -name edited-files ! -name picture-times ! -name '.restore*' -prune \
    -o \( ! -uid "$PUID" -o ! -gid "$PGID" \) -exec chown -h "$PUID:$PGID" {} + 2>/dev/null || true
  export HOME="$config"
  # no-new-privs: nothing it starts, ffmpeg included, can become root again through a setuid program.
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --inh-caps=-all --no-new-privs "$@"
fi
exec "$@"
