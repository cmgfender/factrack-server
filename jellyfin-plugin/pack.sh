#!/bin/sh
# Builds dist/: one zip per Jellyfin, and manifest.json, the catalog entry that lists them.
# Usage: ./pack.sh [the address the zips will be downloaded from] [the catalog entry so far, to add this version to]
set -eu
cd "$(dirname "$0")"
version=$(sed -n 's:.*<Version>\(.*\)</Version>.*:\1:p' Directory.Build.props)
dotnet build -c Release -v q src/Jellyfin.Plugin.Factrack
rm -rf dist && mkdir dist
VERSION="$version" ADDRESS="${1:-https://example.invalid}" BEFORE="${2:-}" python3 - <<'PY'
import datetime, hashlib, json, os, re, shutil, sys, zipfile

address = os.environ["ADDRESS"].rstrip("/")
notes = re.search(rf"^## {re.escape(os.environ['VERSION'])}\n(.*?)(?=^## |\Z)", open("CHANGELOG.md").read(), re.M | re.S)
if not notes:
    sys.exit(f"CHANGELOG.md says nothing about {os.environ['VERSION']}")
notes = notes[1].strip()
about = {
    "guid": "7c3f0a52-5a0e-4d0b-9a63-1f1f6d8f2b7e",
    "name": "Factrack",
    "overview": "Facts about what you're watching, at the moment they matter",
    "description": "Adds a subtitle track of community facts to your films and episodes, each fact timed to its scene in "
                   "your own copy. No other server or account needed.",
    "owner": "cmgfender",
    "category": "Subtitles",
}
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
versions = []
# The last part of the version is higher for the newer Jellyfin, or people who move to it would never be offered its build
for framework, abi, jellyfin, last in (("net10.0", "12.0.0.0", "12", 12), ("net9.0", "10.11.0.0", "10.11", 11)):
    name = f"factrack-{os.environ['VERSION']}-jellyfin-{jellyfin}.zip"
    entry = {"version": f"{os.environ['VERSION']}.{last}", "changelog": notes, "targetAbi": abi, "timestamp": now}
    with zipfile.ZipFile(f"dist/{name}", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(f"src/Jellyfin.Plugin.Factrack/bin/Release/{framework}/Jellyfin.Plugin.Factrack.dll", "Jellyfin.Plugin.Factrack.dll")
        z.write("logo.png")
        z.writestr("meta.json", json.dumps({**about, **entry, "imagePath": "logo.png"}, indent=2))
    # Jellyfin checks downloads against an MD5
    digest = hashlib.md5(open(f"dist/{name}", "rb").read()).hexdigest()
    versions.append({**entry, "sourceUrl": f"{address}/{name}", "checksum": digest})
shutil.copy("logo.png", "dist/logo.png")
open("dist/notes.md", "w").write(notes + "\n")
if os.path.exists(os.environ["BEFORE"]):
    new = {v["version"] for v in versions}
    versions += [v for v in json.load(open(os.environ["BEFORE"]))[0]["versions"] if v["version"] not in new]
json.dump([{**about, "imageUrl": f"{address}/logo.png", "versions": versions}], open("dist/manifest.json", "w"), indent=2)
PY
ls -l dist
