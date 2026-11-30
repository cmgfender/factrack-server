"""Line a shared track up with your copy of the film using its dialogue anchors.

Different copies drift: an extra studio logo shifts everything, an extended cut adds scenes in the middle,
PAL speed-up stretches time by 4%. Each note carries the subtitle line spoken at its moment, so we find that
line in your subtitles and use its time. A note whose line isn't found borrows its neighbours' shift only
when they agree; otherwise it may sit in a scene your copy doesn't have, so it is hidden rather than shown
on the wrong scene.
"""

from __future__ import annotations

import copy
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
    return len(normalize(shorter)) >= 12 and contains_fuzzy(longer, shorter, 0.9)


def match_anchor(anchor_text: str, expected_ms: int, cues: list[Cue], window_ms: int = 15 * 60_000) -> Cue | None:
    """The cue closest to where we expect it that says the anchor line."""
    best = None
    for c in cues:
        if abs(c.start_ms - expected_ms) > window_ms:
            continue
        if _similar(anchor_text, c.text):
            if best is None or abs(c.start_ms - expected_ms) < abs(best.start_ms - expected_ms):
                best = c
    return best


def sync_track(track: dict, cues: list[Cue]) -> tuple[dict, dict]:
    """Return (retimed track, stats). The input track is not modified."""
    out = copy.deepcopy(track)
    notes = sorted(out["notes"], key=lambda n: n["start_ms"])
    ref_runtime = track.get("reference_runtime_ms")
    scale = (cues[-1].end_ms / ref_runtime) if (ref_runtime and cues) else 1.0
    if not 0.9 < scale < 1.1:  # big difference: different cut, not a speed change
        scale = 1.0

    offsets: dict[int, int] = {}
    for i, n in enumerate(notes):
        anchor = n.get("anchor", {})
        ref_ms = anchor.get("cue_start_ms", n["start_ms"])
        cue = match_anchor(anchor.get("text", ""), int(ref_ms * scale), cues)
        if cue:
            offsets[i] = cue.start_ms - ref_ms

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
    out["reference_runtime_ms"] = cues[-1].end_ms if cues else ref_runtime
    stats = {"notes": len(notes), "anchored": len(offsets), "hidden": hidden, "scale": round(scale, 4)}
    return out, stats
