"""Build an installable Kodi ZIP from this checkout, with no network access."""
import ast
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE / "service.factrack"


def build(client):
    addon = ET.parse(ROOT / "addon.xml").getroot()
    name = addon.attrib["id"]
    if name != ROOT.name:
        raise ValueError("Unexpected add-on ID")
    target = HERE / (name + "-" + addon.attrib["version"] + ".zip")
    files = {p.relative_to(ROOT).as_posix(): p for p in ROOT.rglob("*")
             if p.is_file() and p.suffix in {".py", ".png", ".xml", ".po"}
             and not any(s.startswith(".") for s in p.relative_to(ROOT).parts)}
    files["resources/lib/factrack_client.py"] = client
    for required in ("resources/icon.png", "resources/media/box.png", "resources/settings.xml",
                     "resources/lib/title.py", "service.py", "default.py", "resources/lib/catalog.py",
                     "resources/skins/Default/1080i/Factrack.xml", "resources/skins/Default/media/ft-round.png",
                     "resources/skins/Default/media/ft-solid.png", "resources/skins/Default/media/ft-cinema.png"):
        if required not in files:
            raise ValueError("Missing " + required)
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        out = Path(tmp) / target.name
        with zipfile.ZipFile(out, "w") as archive:
            directories = {parent for f in files for parent in (Path(name) / f).parents if parent != Path(".")}
            for directory in sorted(directories):
                entry = zipfile.ZipInfo(directory.as_posix() + "/")
                entry.create_system = 3
                entry.external_attr = (0o40755 << 16) | 0x10
                archive.writestr(entry, b"")
            for member, path in sorted(files.items()):
                data = path.read_bytes()
                if member.endswith(".py"):
                    ast.parse(data, filename=member)
                if member.endswith(".xml"):
                    ET.fromstring(data)
                info = zipfile.ZipInfo(name + "/" + member)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        os.replace(out, target)
    return target


if __name__ == "__main__":
    print(build(Path(sys.argv[1])).name)
