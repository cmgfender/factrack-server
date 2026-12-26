#!/bin/sh
# Makes service.factrack-<version>.zip, the file Kodi installs ("Install from zip file").
# The add-on reads and times facts with the Factrack Python library: one file with no dependencies, copied in here.
#   ./build.sh /path/to/factrack/sdk/python/src/factrack_client/__init__.py
set -eu
cd "$(dirname "$0")"
lib="${1:-}"
if [ -z "$lib" ]; then
  lib=$(mktemp)
  curl -fsSL -o "$lib" https://raw.githubusercontent.com/cmgfender/factrack/main/sdk/python/src/factrack_client/__init__.py
fi
out=$(mktemp -d)
cp -R service.factrack "$out/"
cp "$lib" "$out/service.factrack/resources/lib/factrack_client.py"
find "$out" -name __pycache__ -prune -exec rm -rf {} +
version=$(sed -n 's/.*<addon [^>]*version="\([^"]*\)".*/\1/p' service.factrack/addon.xml)
rm -f "service.factrack-$version.zip"
(cd "$out" && zip -qr - service.factrack) > "service.factrack-$version.zip"
rm -rf "$out"
echo "service.factrack-$version.zip"
