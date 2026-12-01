"""Subtitle rendering: the reference library's (SPEC 8), so this server writes exactly what every other
Factrack app writes. Kept as a module so older imports keep working."""

from __future__ import annotations

from .client import DEFAULT_PREFIX, LINE_WIDTH, LINES_PER_PAGE, clean, fmt, pages, plain, to_srt, to_vtt, wrap  # noqa: F401
from .client import to_combined_srt as _to_combined_srt


def to_combined_srt(track: dict, dialogue: list[tuple[int, int, str]], prefix: str = DEFAULT_PREFIX,
                    italic: bool = True) -> str:
    """One subtitle track with the film's dialogue and the trivia together. `dialogue` is the copy's own
    subtitles as (start_ms, end_ms, text), lines separated by newlines."""
    cues = []
    for s, e, text in dialogue:
        lines = [x for x in text.split("\n") if x.strip()]
        if lines:
            cues.append({"start_ms": s, "end_ms": e, "text": " ".join(lines), "lines": lines})
    return _to_combined_srt(track, cues, prefix, italic)
