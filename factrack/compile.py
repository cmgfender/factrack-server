"""Picking notes (official master or everything; Light, Medium or Heavy; a language). See client.py."""

from .client import (DEFAULT_LANG, DEFAULT_LEVEL, DEFAULT_SET, LEVELS, SETS,  # noqa: F401
                     compile_track, languages, note_text, ranked)


def load_bundle(title_dir):
    """Read a title folder from the community repo layout (title.json + notes/*.json) into one bundle."""
    import json
    from pathlib import Path
    d = Path(title_dir)
    bundle = json.loads((d / "title.json").read_text(encoding="utf-8"))
    bundle["format"] = "factrack-bundle/0.2"
    bundle["notes"] = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((d / "notes").glob("*.json"))]
    for n in bundle["notes"]:
        n.pop("format", None)
    return bundle
