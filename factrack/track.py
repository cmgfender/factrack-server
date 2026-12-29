"""Read and write Factrack data and render it as subtitles.

The server stores one bundle per title (factrack-bundle/0.2): the title, its ranked master (`official`) and
every note. What a player shows is compiled from it for one set, level and language (see compile.py).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import client
from .compile import DEFAULT_LANG, compile_track
from .generate import Note
from .render import DEFAULT_PREFIX, to_srt
from .srt import Cue

FORMAT = "factrack-bundle/0.2"


NEAR_REACH = 3  # look this many cues either side of the anchor for a near line
NEAR_WINDOW_MS = 15 * 60_000  # a near line said again this close isn't one a fitter can trust


def near_lines(cue: Cue, cues: list[Cue]) -> list[dict]:
    """A line just before and one just after the anchor, so other releases that word the anchor differently still
    match. Each is the closest within NEAR_REACH cues that a fitter will try and can trust: at least two words
    (SPEC 6.3 never tries a one-word line like "No!") and not said again within 15 minutes."""
    order = sorted(cues, key=lambda c: c.index)
    at = next((k for k, c in enumerate(order) if c.index == cue.index), None)
    if at is None:
        return []

    def usable(c: Cue) -> bool:
        if len(client.normalize(c.text)) < client.NEAR_MIN_WORDS:
            return False
        return not any(o is not c and abs(o.start_ms - c.start_ms) <= NEAR_WINDOW_MS and client.similar(c.text, o.text)
                       for o in order)

    out = []
    for side in (range(at - 1, max(-1, at - 1 - NEAR_REACH), -1), range(at + 1, min(len(order), at + 1 + NEAR_REACH))):
        pick = next((order[k] for k in side if usable(order[k])), None)
        if pick is not None:
            out.append({"text": pick.text, "cue_start_ms": pick.start_ms})
    return sorted(out, key=lambda x: x["cue_start_ms"])


def build_track(
    notes: list[Note],
    cues: list[Cue],
    imdb: str | None,
    tmdb: int | None,
    title: str,
    model: str,
    edition: str | None = None,
    episode: dict | None = None,
    lang: str = DEFAULT_LANG,
    tvdb: int | None = None,
    ranked_ids: list[str] | None = None,
) -> dict:
    """A bundle from generated notes. `notes` arrive best first; that order becomes the master's ranking
    (or `ranked_ids`, when a title was written in parts)."""
    ranked = sorted(notes, key=lambda n: n.id)  # ids were given in the model's best-first order
    if ranked_ids is not None:
        by_id = {n.id: n for n in notes}
        ranked = [by_id[i] for i in ranked_ids if i in by_id]
    return {
        "format": FORMAT,
        "title": title,
        "ids": {k: v for k, v in {"imdb": imdb, "tmdb": tmdb, "tvdb": tvdb}.items() if v},
        "episode": episode,
        "reference": {"runtime_ms": cues[-1].end_ms if cues else 0, "edition": edition},
        "license": "CC-BY-SA-4.0",
        "official": [n.id for n in ranked],
        "generated": {
            "by": "factrack-server",
            "model": model,
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "notes": [
            {
                "id": n.id,
                "start_ms": n.start_ms,
                "duration_ms": n.duration_ms,
                "anchor": {"text": n.cue.text, "cue_start_ms": n.cue.start_ms, "near": near_lines(n.cue, cues)},
                "lang": lang,
                "text": n.text,
                "category": n.category,
                "sources": [n.source.proof(n.evidence)],
                "origin": "ai",
                "reviewed": False,
            }
            for n in sorted(notes, key=lambda n: n.start_ms)
        ],
    }


def public_bundle(track: dict) -> dict:
    """Keep local scheduling, rejected drafts and edit history out of the shared format."""
    out = {k: v for k, v in track.items() if k not in ("filled", "rejected")}
    generated = out.get("generated")
    if isinstance(generated, dict) and "edited_ids" in generated:
        out["generated"] = {k: v for k, v in generated.items() if k != "edited_ids"}
    return out


def edited_ids(track: dict) -> set[str]:
    """Older bundles have no edit record. Ignore malformed extension data."""
    generated = track.get("generated")
    ids = generated.get("edited_ids") if isinstance(generated, dict) else None
    return {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()


def record_edits(previous: dict | None, track: dict) -> None:
    """Keep corrections with their local backup without changing origin or review status."""
    previous = previous or {}
    track.pop("filled", None)
    if "filled" in previous:
        track["filled"] = previous["filled"]
    generated = previous.get("generated")
    if not isinstance(generated, dict):
        return
    old = {n["id"]: n for n in previous.get("notes") or []}
    edited = edited_ids(previous)
    ids = [n["id"] for n in track["notes"] if n.get("origin") == "ai"
           and (n["id"] in edited or old.get(n["id"]) != n)]
    track["generated"] = dict(generated)
    if ids:
        track["generated"]["edited_ids"] = sorted(ids)
    else:
        track["generated"].pop("edited_ids", None)


def as_bundle(track: dict) -> dict:
    """Upgrade an older factrack/0.1 track (or a compiled 0.2 track) to a bundle. Bundles pass through."""
    if track.get("format") == FORMAT:
        return track
    lang = track.get("language", DEFAULT_LANG)
    notes = []
    old = track.get("notes")
    for n in old if isinstance(old, list) else []:
        if not isinstance(n, dict):
            continue
        n = {k: v for k, v in n.items() if k not in ("sync", "translated_from")}
        n.setdefault("lang", lang)
        notes.append(n)
    out = {
        "format": FORMAT,
        "title": track.get("title", ""),
        "ids": track.get("ids", {}),
        "episode": track.get("episode"),
        "reference": track.get("reference") or {"runtime_ms": track.get("reference_runtime_ms") or 0,
                                                 "edition": track.get("edition")},
        "license": track.get("license", "CC-BY-SA-4.0"),
        "official": [n["id"] for n in notes if isinstance(n.get("id"), str)],
        "notes": notes,
    }
    for k in ("generated", "rejected"):
        if k in track:
            out[k] = track[k]
    return out


def playable(bundle: dict, which: str, level: str, lang: str, categories=None, spoilers: bool = True) -> dict:
    return compile_track(as_bundle(bundle), which, level, lang, categories, spoilers=spoilers)


def write_track(track: dict, path: str | Path) -> None:
    Path(path).write_text(json.dumps(track, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def track_to_srt(track: dict, path: str | Path, prefix: str = DEFAULT_PREFIX, position_top: bool = False) -> None:
    write_replacing(path, to_srt(track, prefix, position_top))


def write_replacing(path: str | Path, text: str, durable: bool = False, new: bool = False) -> None:
    """Write a file next to a video by replacing it, not writing into it: works even when an older copy belongs to
    another user (say root, from before the container ran as 99:100), as long as the folder is writable.
    durable: on the disk before it takes the name, so a power cut leaves the old file or the new one, never an empty or
    cut-off one. new: there must be no file of that name yet (FileExistsError)."""
    import errno
    import os
    path = Path(path)
    import secrets
    tmp = path.with_name(f".factrack-{secrets.token_hex(12)}.tmp")
    stream = tmp.open("x", encoding="utf-8", newline="\n")
    try:
        with stream:
            stream.write(text)
            if durable:
                stream.flush()
                try:
                    os.fsync(stream.fileno())
                except OSError as e:  # some network and FUSE drives don't offer it
                    if e.errno not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP):
                        raise OSError(e.errno, e.strerror, str(path)) from e
        if new:  # a rename would write over a file that appeared meanwhile
            try:
                os.link(tmp, path)
                return
            except FileExistsError:
                raise
            except (OSError, AttributeError):  # a drive without hard links (exFAT, many network shares)
                path.open("x").close()
        try:
            os.replace(tmp, path)
        except OSError:
            if new:
                path.unlink(missing_ok=True)
            raise
    except OSError as e:  # a full disk fails as the text goes out, without a name: which folder needs room, and which to
        if e.errno and e.filename is None:  # look at again once there is, was then unknown and the title waited for the daily check
            raise OSError(e.errno, e.strerror, str(path)) from e
        raise
    finally:
        tmp.unlink(missing_ok=True)
