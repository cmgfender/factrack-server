"""Reference Factrack compiler (spec section "Picking notes").

Turns a title's notes into the single, ready-to-play track an app shows: the official master or every
community note, at Light, Medium or Heavy, in one language. Standard library only, so it can be copied
into any project. The same input always gives the same output.
"""

from __future__ import annotations

import json
from pathlib import Path

LEVELS = {  # minimum time between the starts of two chosen notes
    "light": 12 * 60_000,
    "medium": 5 * 60_000,
    "heavy": 20_000,
}
SETS = ("official", "all")
DEFAULT_SET, DEFAULT_LEVEL, DEFAULT_LANG = "official", "medium", "en"
TITLE_FIELDS = ("title", "ids", "episode", "reference", "license")


def note_text(note: dict, lang: str) -> dict | None:
    """The note's wording in `lang` as {"text", "origin", "reviewed"}, or None if it has none."""
    if note.get("lang", DEFAULT_LANG) == lang:
        return {"text": note["text"], "origin": note["origin"], "reviewed": note["reviewed"]}
    tr = (note.get("translations") or {}).get(lang)
    if tr and tr.get("text"):
        return {"text": tr["text"], "origin": tr.get("origin", "ai"), "reviewed": bool(tr.get("reviewed")),
                "translated_from": note.get("lang", DEFAULT_LANG)}
    return None


def ranked(bundle: dict, which: str) -> list[dict]:
    """Candidate notes, best first. Official: the master's order. All: the master, then every other note."""
    by_id = {n["id"]: n for n in bundle.get("notes", [])}
    official = [by_id[i] for i in bundle.get("official", []) if i in by_id]
    if which == "official":
        return official
    seen = {n["id"] for n in official}
    rest = sorted((n for n in by_id.values() if n["id"] not in seen),
                  key=lambda n: (not n.get("reviewed"), n.get("origin") != "human", n["start_ms"], n["id"]))
    return official + rest


def compile_track(bundle: dict, which: str = DEFAULT_SET, level: str = DEFAULT_LEVEL,
                  lang: str = DEFAULT_LANG) -> dict:
    """Pick notes for one set, level and language. Returns a playable track (format factrack/0.2)."""
    if which not in SETS:
        raise ValueError(f"set must be one of {SETS}")
    if level not in LEVELS:
        raise ValueError(f"level must be one of {tuple(LEVELS)}")
    gap = LEVELS[level]
    chosen: list[dict] = []
    for note in ranked(bundle, which):
        words = note_text(note, lang)
        if words is None:
            continue
        s, e = note["start_ms"], note["start_ms"] + note["duration_ms"]
        if any(abs(s - c["start_ms"]) < gap or (s < c["start_ms"] + c["duration_ms"] and c["start_ms"] < e)
               for c in chosen):
            continue
        out = {k: v for k, v in note.items() if k not in ("lang", "translations", "author", "format")}
        out.update(words)
        chosen.append(out)
    chosen.sort(key=lambda n: (n["start_ms"], n["id"]))
    track = {"format": "factrack/0.2"}
    track.update({k: bundle.get(k) for k in TITLE_FIELDS if k in bundle})
    track.update(language=lang, selection={"set": which, "level": level}, notes=chosen)
    return track


# ---- reading a title from the repo layout ----

def load_bundle(title_dir: str | Path) -> dict:
    """Read tracks/.../{title}/title.json and every notes/*.json into one bundle."""
    d = Path(title_dir)
    bundle = json.loads((d / "title.json").read_text(encoding="utf-8"))
    bundle["format"] = "factrack-bundle/0.2"
    bundle["notes"] = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((d / "notes").glob("*.json"))]
    for n in bundle["notes"]:
        n.pop("format", None)
    return bundle


def languages(bundle: dict) -> list[str]:
    langs = set()
    for n in bundle.get("notes", []):
        langs.add(n.get("lang", DEFAULT_LANG))
        langs.update(k for k, v in (n.get("translations") or {}).items() if v.get("text"))
    return sorted(langs)
