"""Line a shared track up with your copy of the film using its dialogue anchors.

Different copies drift: an extra studio logo shifts everything, an extended cut adds scenes in the middle,
PAL speed-up stretches time by 4%. Each note carries the subtitle line spoken at its moment, so we find that
line in your subtitles and use its time. A note whose line isn't found borrows its neighbours' shift only
when they agree; otherwise it may sit in a scene your copy doesn't have, so it is hidden rather than shown
on the wrong scene.
"""

from __future__ import annotations

import copy
import difflib
from bisect import bisect_left

from .generate import contains_fuzzy, normalize
from .srt import Cue

AGREE_MS = 1500  # neighbouring shifts this close count as the same shift


def _similar(a: str, b: str) -> bool:
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    shorter, longer = (a, b) if len(na) <= len(nb) else (b, a)
    if len(normalize(shorter)) >= 12 and contains_fuzzy(longer, shorter, 0.9):
        return True
    # Same line, transcribed a little differently ("tarred the roof" / "tarred the plate-factory roof").
    return min(len(na), len(nb)) >= 12 and difflib.SequenceMatcher(None, na, nb, autojunk=False).ratio() >= 0.85


def _candidates(cues: list[Cue]) -> list[list[tuple[int, str]]]:
    """Every cue; then, as a fallback, every pair of back-to-back cues (one release splits a line that another
    keeps whole). Single lines are tried first so a pair never wins over the exact line."""
    singles = [(c.start_ms, c.text) for c in cues]
    pairs = [(a.start_ms, f"{a.text} {b.text}") for a, b in zip(cues, cues[1:]) if b.start_ms - a.end_ms <= 1500]
    return [singles, pairs]


def match_anchor(anchor_text: str, expected_ms: int, cues: list[Cue], window_ms: int = 15 * 60_000,
                 candidates: list[list[tuple[int, str]]] | None = None) -> int | None:
    """Start time of the line closest to where we expect it that says the anchor line."""
    for group in candidates if candidates is not None else _candidates(cues):
        best = None
        for start, text in group:
            if abs(start - expected_ms) > window_ms:
                continue
            if _similar(anchor_text, text) and (best is None or abs(start - expected_ms) < abs(best - expected_ms)):
                best = start
        if best is not None:
            return best
    return None


def _anchors(note: dict) -> list[tuple[str, int]]:
    """The note's anchor line, then the nearby lines it also records, as (text, start in the reference)."""
    a = note.get("anchor", {})
    out = [(a.get("text", ""), a.get("cue_start_ms", note["start_ms"]))]
    out += [(x.get("text", ""), x["cue_start_ms"]) for x in a.get("near", []) if "cue_start_ms" in x]
    return [(t, ms) for t, ms in out if t]


def sync_track(track: dict, cues: list[Cue]) -> tuple[dict, dict]:
    """Return (retimed track, stats). The input track is not modified."""
    out = copy.deepcopy(track)
    notes = sorted(out["notes"], key=lambda n: n["start_ms"])
    ref_runtime = track.get("reference_runtime_ms") or (track.get("reference") or {}).get("runtime_ms")
    scale = (cues[-1].end_ms / ref_runtime) if (ref_runtime and cues) else 1.0
    if not 0.9 < scale < 1.1:  # big difference: different cut, not a speed change
        scale = 1.0

    offsets: dict[int, int] = {}
    cands = _candidates(cues)
    for i, n in enumerate(notes):
        for text, ref_ms in _anchors(n):
            found = match_anchor(text, int(ref_ms * scale), cues, candidates=cands)
            if found is not None:
                offsets[i] = found - ref_ms
                break

    matched = sorted(offsets)
    uniform = bool(matched) and max(offsets.values()) - min(offsets.values()) <= AGREE_MS
    kept, hidden = [], []
    for i, n in enumerate(notes):
        if i in offsets:
            n["start_ms"] = max(0, n["start_ms"] + offsets[i])
            n.setdefault("sync", {})["method"] = "anchor"
        elif matched:
            # Borrow the neighbours' shift only when it's unambiguous. If the shift changes around this
            # note, a scene was added or cut here, and the note may belong to a scene this copy lacks.
            j = bisect_left(matched, i)
            before = offsets[matched[j - 1]] if j > 0 else None
            after = offsets[matched[j]] if j < len(matched) else None
            sides = [o for o in (before, after) if o is not None]
            agree = (len(sides) == 2 and abs(sides[0] - sides[1]) <= AGREE_MS) or (len(sides) == 1 and uniform)
            if not agree:
                hidden.append(n.get("id"))
                continue
            n["start_ms"] = max(0, n["start_ms"] + round(sum(sides) / len(sides)))
            n.setdefault("sync", {})["method"] = "neighbour"
        else:
            n["start_ms"] = int(n["start_ms"] * scale)
            n.setdefault("sync", {})["method"] = "scaled"
        kept.append(n)
    notes = kept
    out["notes"] = notes
    fitted_runtime = cues[-1].end_ms if cues else ref_runtime
    if "reference" in out:
        out["reference"] = dict(out["reference"] or {}, runtime_ms=fitted_runtime)
    else:
        out["reference_runtime_ms"] = fitted_runtime
    stats = {"notes": len(notes), "anchored": len(offsets), "hidden": hidden, "scale": round(scale, 4)}
    return out, stats
