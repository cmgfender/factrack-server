"""Check Factrack data: the JSON Schemas plus rules a schema can't express.

Mirrors tools/validate.py in the factrack repo. Accepts a playable track (factrack/0.2), a note, a title or a
bundle; an old factrack/0.1 track is upgraded to a bundle first.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

from .client import columns
from .generate import copied_from

KINDS = {
    "factrack-note/0.2": "factrack-note-0.2",
    "factrack-title/0.2": "factrack-title-0.2",
    "factrack-bundle/0.2": "factrack-bundle-0.2",
    "factrack/0.2": "factrack-0.2",
}
MAX_CPS = 20


def load_schema(kind: str = "factrack-bundle-0.2") -> dict:
    return json.loads(resources.files("factrack").joinpath(f"schema/{kind}.schema.json").read_text())


def note_problems(n: dict, runtime: int | None = None) -> list[str]:
    out, nid = [], n.get("id")
    dur = n.get("duration_ms") or 0
    texts = [(n.get("lang", "en"), str(n.get("text", "")))]
    texts += [(lang, str(t.get("text", ""))) for lang, t in (n.get("translations") or {}).items() if isinstance(t, dict)]
    for lang, text in texts:
        if re.search(r"https?://", text):
            out.append(f"note {nid} ({lang}): put links in sources, not in the note text")
        width = columns(text)  # SPEC 3.4: 50 ms per column, so Chinese, Japanese and Korean characters count two
        if dur and width * 1000 / dur > MAX_CPS:
            out.append(f"note {nid} ({lang}): too fast to read ({width} characters in {dur / 1000:g} s; "
                       f"allow at least {-(-width * 1000 // MAX_CPS) / 1000:g} s)")
    for src in n.get("sources") or []:
        if isinstance(src, dict) and copied_from(texts[0][1], str(src.get("quote", ""))):
            out.append(f"note {nid}: reword it; it copies the source sentence")
    if runtime and isinstance(n.get("start_ms"), int) and n["start_ms"] > runtime:
        out.append(f"note {nid} starts after the end of the film")
    return out


def _plain(err) -> str:
    """A schema error in words a person can act on, never a regular expression or a 5,000-character echo."""
    field = str(err.path[-1]) if err.path else ""
    v, inst = err.validator, err.instance
    if v == "maxLength":
        return f"too long: {err.validator_value} characters at most (this has {len(inst)})"
    if v == "minLength":
        return "empty"
    if v == "pattern" and field in ("text",):
        return "a note can't contain < > { }, tabs or line breaks"
    if v == "pattern" and field == "url":
        return "the link must be a web address starting with http:// or https://"
    if v == "pattern" and field in ("lang", "language"):
        return f"{_short(inst)} isn't a language code like en or pt-BR"
    if v == "pattern" and field == "id":
        return f"{_short(inst)} isn't a usable id (lowercase letters, digits and dashes)"
    if v == "pattern":
        return f"{_short(inst)} isn't in the right form"
    if v == "required":
        return err.message
    if v in ("type", "enum", "minimum", "maximum", "const", "format"):
        return f"{_short(inst)} {err.message.split(' ', 1)[-1] if repr(inst) in err.message else err.message}"
    return err.message if len(err.message) <= 200 else err.message[:200] + "…"


def _short(v) -> str:
    r = repr(v)
    return r if len(r) <= 40 else r[:37] + "…"


def validate_track(track: dict, path: Path | None = None) -> list[str]:
    """Return a list of plain-English problems (empty means valid)."""
    if not isinstance(track, dict):
        return ["not a Factrack track: the file must hold one JSON object"]
    if track.get("format") == "factrack/0.1":
        from .track import as_bundle
        track = as_bundle(track)
    kind = KINDS.get(track.get("format"))
    if kind is None:
        return [f"format must be one of: {', '.join(KINDS)}"]
    problems = []
    import jsonschema  # 9 MB that most servers never need: only facts written, imported or shared here are checked
    for err in sorted(jsonschema.Draft202012Validator(load_schema(kind)).iter_errors(track), key=lambda e: list(e.path)):
        where = "/".join(str(p) for p in err.path) or "(top level)"
        problems.append(f"{where}: {_plain(err)}")
    if kind == "factrack-note-0.2":
        return problems + note_problems(track)
    notes = [n for n in track.get("notes") or [] if isinstance(n, dict)]
    ids = [n.get("id") for n in notes]
    dupes = sorted({str(i) for i in ids if ids.count(i) > 1})
    if dupes:
        problems.append(f"duplicate note ids: {', '.join(dupes)}")
    runtime = (track.get("reference") or {}).get("runtime_ms")
    for n in notes:
        problems += note_problems(n, runtime)
    if kind == "factrack-bundle-0.2":
        missing = [i for i in track.get("official", []) if i not in ids]
        if missing:
            problems.append(f"official list names notes that don't exist: {', '.join(missing)}")
    if kind == "factrack-0.2":
        ordered = sorted(notes, key=lambda n: n.get("start_ms", 0))
        for a, b in zip(ordered, ordered[1:]):
            if a["start_ms"] + a.get("duration_ms", 0) > b["start_ms"]:
                problems.append(f"notes {a.get('id')} and {b.get('id')} overlap on screen")
    return problems


def validate_file(path: str | Path) -> list[str]:
    p = Path(path)
    try:
        track = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return [f"not valid JSON: {e}"]
    except UnicodeDecodeError:
        return ["not a text file in UTF-8"]
    except RecursionError:
        return ["not a Factrack track: its JSON is nested too deep"]
    except OSError as e:  # no such file, a folder, no permission
        return [f"can't be read: {e.strerror or e}"]
    return validate_track(track, p)
