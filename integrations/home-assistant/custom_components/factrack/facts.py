"""Which fact is on screen. No Home Assistant in here, so it can be tested alone."""
from __future__ import annotations


def position(session: dict, since_s: float) -> int:
    """Where the film is now: the last report, moved on by the time since while it plays."""
    at = int(session.get("position_ms") or 0)
    if session.get("state") != "playing":
        return at
    rate = session.get("rate")
    return at + int(since_s * 1000 * (rate if isinstance(rate, (int, float)) and rate > 0 else 1.0))


def _times(note: dict) -> tuple[int, int] | None:
    start, length = note.get("start_ms"), note.get("duration_ms")
    if type(start) is not int or type(length) is not int or length <= 0:
        return None
    return start, start + length


def on_screen(notes: list[dict], at_ms: int) -> dict | None:
    """The fact showing at that moment: start <= t < start + duration (SPEC 5). The later one if two overlap."""
    showing = [n for n in notes if (t := _times(n)) and t[0] <= at_ms < t[1]]
    return max(showing, key=lambda n: n["start_ms"]) if showing else None


def next_change_ms(notes: list[dict], at_ms: int) -> int | None:
    """How long until a fact comes or goes, in film time."""
    edges = [e for n in notes if (t := _times(n)) for e in t if e > at_ms]
    return min(edges) - at_ms if edges else None


def coming(notes: list[dict], at_ms: int) -> dict | None:
    later = [n for n in notes if (t := _times(n)) and t[0] > at_ms]
    return min(later, key=lambda n: n["start_ms"]) if later else None


def pick(sessions: list[dict]) -> dict | None:
    """The one to show when several things play: one that is playing before one that is paused, newest report first."""
    mine = [s for s in sessions if isinstance(s, dict) and s.get("state") in ("playing", "paused", "buffering")]
    return min(mine, key=lambda s: (s["state"] != "playing", s.get("age_ms") or 0)) if mine else None
