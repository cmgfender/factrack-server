"""Maximalist: as many notes as the film has room for.

The spec's levels only pick from the notes a title has, and Heavy already shows nearly all of them. So Maximalist is
two things, neither of which changes the format:

- what a player shows: every note (the `all` set) at Heavy spacing, see `pick`;
- what this server writes: when the timeline has stretches longer than `fill_every_s` with no note, the AI is asked
  for notes for those stretches only, with the same proof rules and AI limits as any AI note, see `gaps`.
"""

from __future__ import annotations

MAXIMALIST = "maximalist"
AMOUNTS = ("light", "medium", "heavy", MAXIMALIST)  # what the server's Amount setting may be
EDGE_MS = 60_000  # the first and last minute (logos, credits) are never counted as empty


def pick(which: str, level: str) -> tuple[str, str]:
    """The spec set and level to compile for a server Amount: Maximalist plays every note at Heavy spacing."""
    return ("all", "heavy") if level == MAXIMALIST else (which, level)


def _ms(c, k):
    return getattr(c, k) if hasattr(c, k) else c[k]


def gaps(starts: list[int], cues, every_ms: int) -> list[tuple[int, int]]:
    """Stretches with dialogue where no note starts for longer than every_ms: [(from_ms, to_ms)], longest first.

    Only dialogue counts, so a silent battle or the end credits isn't padded with notes that would have no line to
    hang on. The edges of each stretch stay every_ms/2 clear of the notes around it."""
    if not cues or every_ms <= 0:
        return []
    first = _ms(cues[0], "start_ms") + EDGE_MS
    last = max(_ms(c, "end_ms") for c in cues) - EDGE_MS
    if last <= first:
        return []
    marks = sorted({min(max(s, first), last) for s in starts} | {first - every_ms // 2, last + every_ms // 2})
    out = []
    for a, b in zip(marks, marks[1:]):
        lo, hi = a + every_ms // 2, b - every_ms // 2
        if b - a <= every_ms or hi <= lo:
            continue
        if any(lo <= _ms(c, "start_ms") < hi for c in cues):
            out.append((lo, hi))
    return sorted(out, key=lambda g: (g[0] - g[1], g[0]))


def slots(spans: list[tuple[int, int]], every_ms: int) -> int:
    """About how many notes the stretches have room for at one note every every_ms."""
    return sum(max(1, (hi - lo) // every_ms + 1) for lo, hi in spans)


def describe(spans: list[tuple[int, int]], clock) -> str:
    """For the model: which stretches to write for, in film order."""
    return ", ".join(f"{clock(lo)} to {clock(hi)}" for lo, hi in sorted(spans))
