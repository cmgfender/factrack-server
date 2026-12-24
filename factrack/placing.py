"""A last look at where a fit put the facts, before a file is written or a player is told. The fit reads a copy's
dialogue; these are the three ways a broken subtitle file misled it, found by breaking real tracks' dialogue in known
ways. A fact at the wrong moment is worse than one that isn't shown."""

from __future__ import annotations

import bisect

BEFORE_START_MS = 20_000  # a fact this much before the copy's first moment isn't in it (a trimmed logo is shorter)
SLACK_MS = 5_000          # facts pinned to neighbouring lines may trade places by this much
APART_MS = 10_000         # one shift for the whole copy: releases drift by a few seconds, no more
LOST_MS = 20 * 60_000     # no edition loses this much in one go; an incomplete subtitle file does


def _shifts(track: dict, fitted: dict, speed: float) -> list[tuple[int, int, dict]]:
    """(time in the reference, time in this copy, note) for every note that was placed, in the film's order."""
    was = {n.get("id"): n.get("start_ms") for n in track.get("notes") or [] if isinstance(n, dict)}
    out = [(int(was[n["id"]] * speed), n["start_ms"], n) for n in fitted.get("notes") or []
           if isinstance(was.get(n.get("id")), (int, float)) and isinstance(n.get("start_ms"), (int, float))]
    return sorted(out, key=lambda x: (x[0], x[1]))


def another_films(track: dict, fitted: dict, stats: dict) -> bool:
    """The few lines that matched are all over the place: another film's or episode's subtitles share a "Get out of
    here!" or three with this one. They say nothing about its timing."""
    lines, total = stats.get("anchored") or 0, len(track.get("notes") or [])
    if not 1 <= lines <= 6 or lines * 4 > total or stats.get("timing_matches"):
        return False
    if lines == 1:  # one line out of many is chance, and it moved every fact
        return total >= 8
    moved = [at - ref for ref, at, _ in _shifts(track, fitted, stats.get("speed") or 1)]
    return bool(moved) and max(moved) - min(moved) > APART_MS


def misplaced(track: dict, fitted: dict, stats: dict) -> list[str]:
    """Ids of the facts that can't be where the fit put them. A copy may lose scenes or gain advertisements, and what
    remains keeps its order: a fact that jumped to before its neighbours was pinned to a chance repeat of its line,
    most often past the end of an incomplete subtitle file. And a fact from before the copy begins (its second half,
    or a recording started late) was piled up at 0:00 with the others."""
    if not stats.get("anchored"):
        return []
    placed = _shifts(track, fitted, stats.get("speed") or 1)
    early = {n["id"] for ref, at, n in placed if at <= 0 and ref >= BEFORE_START_MS}
    placed = [x for x in placed if x[2]["id"] not in early]
    # Past the end of an incomplete file, a chance repeat of a late line pulled the facts around it back an hour or
    # more. On either side of such a leap, the larger part is the copy.
    parts: list[list] = [[]]
    for x in placed:
        if parts[-1] and (x[1] - x[0]) - (parts[-1][-1][1] - parts[-1][-1][0]) < -LOST_MS:
            parts.append([])
        parts[-1].append(x)
    copy = max(parts, key=len)
    early |= {x[2]["id"] for part in parts if part is not copy for x in part}
    placed = copy
    # The longest run that keeps its order (patience sorting); whatever isn't in it moved against it
    ends: list[int] = []
    last: list[int] = []
    back: list[int | None] = []
    for i, (_, at, _) in enumerate(placed):
        k = bisect.bisect_right(ends, at)
        back.append(last[k - 1] if k else None)
        if k == len(ends):
            ends.append(at)
            last.append(i)
        else:
            ends[k], last[k] = at, i
    keep, i = set(), last[-1] if last else None
    while i is not None:
        keep.add(i)
        i = back[i]
    order = sorted(keep)
    out = []
    for i, (_, at, note) in enumerate(placed):
        if i in keep:
            continue
        j = bisect.bisect_left(order, i)
        after = placed[order[j - 1]][1] if j else None
        before = placed[order[j]][1] if j < len(order) else None
        if (after is not None and at < after - SLACK_MS) or (before is not None and at > before + SLACK_MS):
            out.append(note["id"])
    return [*early, *out]


def without(fitted: dict, stats: dict, ids: list[str]) -> tuple[dict, dict]:
    gone = set(ids)
    notes = [n for n in fitted["notes"] if n.get("id") not in gone]
    return (dict(fitted, notes=notes),
            {**stats, "notes": len(notes), "hidden": [*stats.get("hidden", []), *ids]})


def checked(track: dict, fitted: dict, stats: dict) -> tuple[dict, dict]:
    """What the fit made of a copy's dialogue, without what can't be right. Subtitle files and the answers apps get
    both go through here, so they never disagree about a fact."""
    if another_films(track, fitted, stats):
        return track, {"notes": len(track["notes"]), "anchored": 0, "hidden": [], "speed": 1}
    if wrong := misplaced(track, fitted, stats):
        return without(fitted, stats, wrong)
    return fitted, stats
