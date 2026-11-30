"""Reference Factrack -> SRT converter (spec section "Rendering as subtitles").

Standard library only, so it can be copied into any project. The same input always gives
byte-identical output; the test vectors in the factrack repo pin that down.
"""

from __future__ import annotations

import re

DEFAULT_PREFIX = "ⓘ "  # "ⓘ "
LINE_WIDTH = 42
LINES_PER_PAGE = 2


def fmt(ms: int) -> str:
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def wrap(text: str, width: int = LINE_WIDTH) -> list[str]:
    """Greedy word wrap. A single word longer than the width gets a line of its own."""
    lines: list[str] = []
    line = ""
    for word in text.split(" "):
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= width:
            line += " " + word
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def pages(text: str) -> list[list[str]]:
    """Split text into on-screen pages of at most two lines, with no stranded half-empty page.

    Lines are balanced: if the text needs P pages at the full width, it is re-wrapped at the
    widest width (42 or less) that gives exactly 2P lines, so every page has two lines of similar
    length. If no width gives exactly 2P lines, the plain 42-character wrap is used.
    """
    lines = wrap(text)
    if len(lines) <= 1:
        return [lines] if lines else [[""]]
    target = 2 * -(-len(lines) // LINES_PER_PAGE)
    best = lines
    for width in range(LINE_WIDTH, 0, -1):
        cand = wrap(text, width)
        if len(cand) == target:
            best = cand
            break
        if len(cand) > target:
            break
    return [best[i : i + LINES_PER_PAGE] for i in range(0, len(best), LINES_PER_PAGE)]


def split_duration(start: int, duration: int, page_list: list[list[str]]) -> list[tuple[int, int]]:
    """Share the note's time between its pages in proportion to their characters.

    Page boundaries are rounded down to whole milliseconds; the last page always ends exactly
    at start + duration.
    """
    sizes = [sum(len(l) for l in p) for p in page_list]
    total = sum(sizes) or 1
    spans, acc = [], 0
    for i, size in enumerate(sizes):
        s = start + (duration * acc) // total
        acc += size
        e = start + duration if i == len(sizes) - 1 else start + (duration * acc) // total
        spans.append((s, e))
    return spans


def to_srt(track: dict, prefix: str = DEFAULT_PREFIX, position_top: bool = False) -> str:
    notes = sorted(track.get("notes", []), key=lambda n: (n["start_ms"], n["id"]))
    out: list[str] = []
    n_cue = 0
    for note in notes:
        text = clean(prefix + clean(note["text"])) if prefix.strip() else clean(note["text"])
        pl = pages(text)
        for (s, e), page in zip(split_duration(note["start_ms"], note["duration_ms"], pl), pl):
            n_cue += 1
            body = "\n".join(page)
            if position_top:
                body = "{\\an8}" + body
            out.append(f"{n_cue}\n{fmt(s)} --> {fmt(e)}\n{body}\n")
    return "\n".join(out)


def _note_pages(track: dict, prefix: str) -> list[tuple[int, int, list[str]]]:
    """Every on-screen page of every note as (start, end, lines), in order."""
    out = []
    for note in sorted(track.get("notes", []), key=lambda n: (n["start_ms"], n["id"])):
        text = clean(prefix + clean(note["text"])) if prefix.strip() else clean(note["text"])
        pl = pages(text)
        for (s, e), page in zip(split_duration(note["start_ms"], note["duration_ms"], pl), pl):
            out.append((s, e, page))
    return out


def to_combined_srt(track: dict, dialogue: list[tuple[int, int, str]], prefix: str = DEFAULT_PREFIX,
                    italic: bool = True) -> str:
    """One subtitle track with the film's dialogue and the trivia together.

    `dialogue` is the copy's own subtitles as (start_ms, end_ms, text). The timeline is cut at every
    start and end; each slice shows the trivia page (in italics, above) and the dialogue (below) active
    in it. Neighbouring slices with identical text are joined. Nothing overlaps, so every player shows
    both, with no positioning tags needed.
    """
    trivia = _note_pages(track, prefix)
    events = [(s, e, "t", lines) for s, e, lines in trivia]
    events += [(s, e, "d", [l for l in text.split("\n") if l.strip()]) for s, e, text in dialogue if e > s]
    cuts = sorted({t for s, e, _, _ in events for t in (s, e)})
    slices: list[list] = []
    for a, b in zip(cuts, cuts[1:]):
        active = [ev for ev in events if ev[0] <= a and ev[1] >= b]
        if not active:
            continue
        t_lines = [l for ev in active if ev[2] == "t" for l in ev[3]]
        d_lines = [l for ev in active if ev[2] == "d" for l in ev[3]]
        if italic:
            t_lines = [f"<i>{l}</i>" for l in t_lines]
        body = "\n".join(t_lines + d_lines)
        if slices and slices[-1][1] == a and slices[-1][2] == body:
            slices[-1][1] = b
        else:
            slices.append([a, b, body])
    return "\n".join(f"{i}\n{fmt(a)} --> {fmt(b)}\n{body}\n" for i, (a, b, body) in enumerate(slices, 1))
