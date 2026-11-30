"""Check a Factrack file: the JSON Schema plus rules a schema can't express."""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

import jsonschema

from .generate import copied_from


def load_schema() -> dict:
    return json.loads(resources.files("factrack").joinpath("schema/factrack-0.1.schema.json").read_text())


def validate_track(track: dict, path: Path | None = None) -> list[str]:
    """Return a list of plain-English problems (empty means valid)."""
    problems = []
    validator = jsonschema.Draft202012Validator(load_schema())
    for err in sorted(validator.iter_errors(track), key=lambda e: list(e.path)):
        where = "/".join(str(p) for p in err.path) or "(top level)"
        problems.append(f"{where}: {err.message}")
    notes = track.get("notes") if isinstance(track.get("notes"), list) else []

    ids = [n.get("id") for n in notes if isinstance(n, dict)]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        problems.append(f"duplicate note ids: {', '.join(map(str, dupes))}")

    ordered = sorted((n for n in notes if isinstance(n, dict) and "start_ms" in n), key=lambda n: n["start_ms"])
    for a, b in zip(ordered, ordered[1:]):
        if a["start_ms"] + a.get("duration_ms", 0) > b["start_ms"]:
            problems.append(f"notes {a.get('id')} and {b.get('id')} overlap on screen")
    runtime = track.get("reference_runtime_ms")
    for n in ordered:
        if runtime and n["start_ms"] > runtime:
            problems.append(f"note {n.get('id')} starts after the end of the film")
        text = str(n.get("text", ""))
        nid = n.get("id")
        if re.search(r"https?://", text):
            problems.append(f"note {nid}: put links in sources, not in the note text")
        dur = n.get("duration_ms") or 0
        if dur and len(text) * 1000 / dur > 20:
            problems.append(f"note {nid}: too fast to read ({len(text)} characters in {dur / 1000:g} s; "
                            f"allow at least {-(-len(text) * 1000 // 20) / 1000:g} s)")
        for src in n.get("sources") or []:
            if isinstance(src, dict) and copied_from(text, str(src.get("quote", ""))):
                problems.append(f"note {nid}: reword it; it copies the source sentence")

    if path is not None:
        problems += _check_path(track, path)
    return problems


def _check_path(track: dict, path: Path) -> list[str]:
    imdb = (track.get("ids") or {}).get("imdb")
    ep = track.get("episode")
    parts = path.as_posix().split("/")
    if "tracks" not in parts:
        return []
    rel = "/".join(parts[parts.index("tracks") + 1 :])
    suffix = ""
    if ep:
        expected = f"tv/{imdb}/s{ep['season']:02}e{ep['episode']:02}{suffix}.json"
    else:
        expected = f"movies/{imdb}{suffix}.json"
    if imdb and rel != expected:
        return [f"file should be at tracks/{expected} (it's at tracks/{rel})"]
    return []


def validate_file(path: str | Path) -> list[str]:
    p = Path(path)
    try:
        track = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return [f"not valid JSON: {e}"]
    return validate_track(track, p)
