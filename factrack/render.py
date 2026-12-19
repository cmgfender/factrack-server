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


# ---- How 0.4.0 and earlier wrote these files (they kept no receipts before 0.3.2): a file that matches one of these
# exactly is ours to replace when upgrading. Never used to write anything.

def _legacy_wrap(text: str, width: int = LINE_WIDTH) -> list[str]:
    """As wrap, with 0.4.0's columns: only Chinese and Japanese counted two (Korean and emoji one)."""
    from .client import _units, is_wide

    def cols(t: str) -> int:
        return sum(2 if is_wide(c) else 1 for c in t)
    lines: list[str] = []
    line = ""
    for sep, piece in _units(text):
        if not line:
            line = piece
        elif cols(line) + cols(sep) + cols(piece) <= width:
            line += sep + piece
        else:
            lines.append(line)
            line = piece
    if line:
        lines.append(line)
    return lines


def _legacy_pages(text: str) -> list[list[str]]:
    lines = _legacy_wrap(text)
    if len(lines) <= 1:
        return [lines] if lines else [[""]]
    target = 2 * -(-len(lines) // LINES_PER_PAGE)
    best = lines
    for width in range(LINE_WIDTH, 0, -1):
        cand = _legacy_wrap(text, width)
        if len(cand) == target:
            best = cand
            break
        if len(cand) > target:
            break
    return [best[i: i + LINES_PER_PAGE] for i in range(0, len(best), LINES_PER_PAGE)]


def _legacy_note_pages(track: dict, prefix: str) -> list[tuple[int, int, list[str]]]:
    from .client import UNCHECKED_LABEL, _list, _trim, split_duration, unchecked, usable
    out = []
    for note in sorted([n for n in _list((track or {}).get("notes")) if usable(n)], key=lambda n: (n["start_ms"], n["id"])):
        body = plain(clean(note["text"]))
        text = clean(prefix + body) if _trim(prefix) else body
        if unchecked(note):
            text = clean(text + " (" + plain(clean(UNCHECKED_LABEL)) + ")")
        pl = _legacy_pages(text)
        for (s, e), page in zip(split_duration(note["start_ms"], note["duration_ms"], pl), pl):
            out.append((s, e, page))
    return out


def legacy_to_srt(track: dict, prefix: str = DEFAULT_PREFIX) -> str:
    return "\n".join(f"{i}\n{fmt(s)} --> {fmt(e)}\n" + "\n".join(page) + "\n"
                     for i, (s, e, page) in enumerate(_legacy_note_pages(track, prefix), 1))


def legacy_to_combined_srt(track: dict, dialogue: list[tuple[int, int, str]], prefix: str = DEFAULT_PREFIX) -> str:
    events = [(s, e, "t", lines) for s, e, lines in _legacy_note_pages(track, prefix)]
    for s, e, text in dialogue:
        lines = [x for x in text.split("\n") if x.strip()]
        if lines and e > s:
            events.append((s, e, "d", lines))
    cuts = sorted({t for s, e, _, _ in events for t in (s, e)})
    slices: list[list] = []
    for a, b in zip(cuts, cuts[1:]):
        active = [ev for ev in events if ev[0] <= a and ev[1] >= b]
        if not active:
            continue
        body = "\n".join([f"<i>{x}</i>" for ev in active if ev[2] == "t" for x in ev[3]]
                         + [x for ev in active if ev[2] == "d" for x in ev[3]])
        if slices and slices[-1][1] == a and slices[-1][2] == body:
            slices[-1][1] = b
        else:
            slices.append([a, b, body])
    return "\n".join(f"{i}\n{fmt(a)} --> {fmt(b)}\n{body}\n" for i, (a, b, body) in enumerate(slices, 1))
