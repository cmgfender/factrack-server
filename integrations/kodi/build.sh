#!/bin/sh
# Use the same SDK the server suite tested. A local SDK path is optional.
set -eu
here=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
exec python3 "$here/package_addon.py" "${1:-$here/../../factrack/client.py}"
