"""Minimal SRT reading and writing."""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass
from pathlib import Path

_TIME = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})")  # loose: real files have 00:00:0,500
_TAGS = re.compile(r"<[^>]+>|\{\\[^}]*\}")
LINE_MAX = 2000  # no line of dialogue is longer; on a junk one, looking for tags takes the square of its length, and
#                  nothing else on the server ran meanwhile (100 kB of "<": ten seconds; a megabyte: a quarter of an hour)
FILE_MAX = 32 * 1024 * 1024  # a whole series' dialogue is a few MB; anything bigger only has a subtitle file's name
_ITALIC = re.compile(r"<\s*(/?)\s*i\s*>|\{\\i([01])\}", re.I)  # <i>, </i>, and the {\i1} {\i0} of converted ASS files


@dataclass
class Cue:
    index: int  # 1-based position in the file after cleanup
    start_ms: int
    end_ms: int
    text: str
    lines: tuple[str, ...] = ()  # original line breaks, tags removed
    styled: tuple[str, ...] = ()  # the same lines keeping only their italics, as <i>...</i> closed on each line


def parse_time(value: str) -> int:
    m = _TIME.search(value)
    if not m:
        raise ValueError(f"bad SRT timestamp: {value!r}")
    h, mnt, s, ms = m.groups()
    return ((int(h) * 60 + int(mnt)) * 60 + int(s)) * 1000 + int(ms.ljust(3, "0"))


def format_time(ms: int) -> str:
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def read_srt(path: str | Path) -> list[Cue]:
    with open(path, "rb") as f:
        raw = f.read(FILE_MAX + 1)
    if len(raw) > FILE_MAX:
        return []
    enc, mark = wide_charset(raw)
    if enc:  # a file cut short or damaged is read as far as it goes, never an error
        return parse_srt(raw[mark:].decode(enc, errors="replace").rstrip("\ufffd"))
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    return parse_srt(text)


def wide_charset(raw: bytes) -> tuple[str | None, int]:
    """(UTF-32 or UTF-16 with its byte order, length of the byte-order mark), or (None, 0). Windows subtitle tools write
    these with a mark or without one."""
    if raw[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
        return ("utf-32-le" if raw[0] == 0xFF else "utf-32-be"), 4
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return ("utf-16-le" if raw[0] == 0xFF else "utf-16-be"), 2
    # Dense non-Latin dialogue may contain too few zero bytes to tell the
    # encoding by counting. The timing arrow is ASCII even in those files.
    sample = raw[:4096]
    if b"\x00" in sample:
        for enc, width in (("utf-32-le", 4), ("utf-32-be", 4), ("utf-16-le", 2), ("utf-16-be", 2)):
            offset = sample.find("-->".encode(enc))
            if offset >= 0 and offset % width == 0:
                return enc, 0
    if len(raw) >= 4 and sample.count(b"\x00") * 3 > len(sample):
        if sample.count(b"\x00\x00\x00") * 6 > len(sample):
            return ("utf-32-le" if raw[1:4] == b"\x00\x00\x00" else "utf-32-be"), 0
        return ("utf-16-le" if raw[1:2] == b"\x00" else "utf-16-be"), 0
    return None, 0


def _timing(line: str) -> bool:
    if "-->" not in line:
        return False
    a, b = line.split("-->", 1)
    return bool(_TIME.search(a) and _TIME.search(b))


def _pieces(text: str) -> list[list[str]]:
    """Each block's non-empty lines. A block holding a second timing line (a file missing the blank line between two
    cues, which is common) is cut there, and a cue number on the line before it goes with the new cue (SPEC 6.1)."""
    out = []
    for block in re.split(r"\r?\n[ \t\f\v\u00a0\u3000]*\r?\n", text.strip()):
        cur: list[str] = []
        seen = False
        for ln in re.split(r"\r?\n", block):
            if len(ln) > LINE_MAX or not ln.strip():
                continue
            if seen and _timing(ln):
                nxt = [cur.pop()] if len(cur) > 1 and cur[-1].strip().isdigit() else []
                out.append(cur)
                cur = nxt
            seen = seen or _timing(ln)
            cur.append(ln)
        out.append(cur)
    return out


def parse_srt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    text = text[1:] if text.startswith("\ufeff") else text
    # Line ends as Windows (CRLF), doubled by a second conversion (CR CR LF) or as classic Mac OS (CR alone): a file
    # with CR alone read as one long line, so a title with only that file was marked as having no subtitles.
    text = re.sub(r"\r+\n", "\n", text).replace("\r", "\n")
    for lines in _pieces(text):
        timing_i = next((i for i, ln in enumerate(lines) if _timing(ln)), None)
        if timing_i is None:
            continue
        start_s, end_s = lines[timing_i].split("-->", 1)
        raw, styled = _lines(lines[timing_i + 1:])
        body = " ".join(raw)
        if not body:
            continue
        try:
            start, end = parse_time(start_s), parse_time(end_s)
        except ValueError:
            continue  # one broken line (often an ad tacked on at the end) never costs the whole file
        if end <= start:  # a damaged or empty timing must not count as dialogue
            continue
        cues.append(Cue(len(cues) + 1, start, end, body, raw, styled))
    # In time order, numbered again: a stray line out of place (an ad at 0:00:00 at the end of the file) must not
    # end up last, where it would pass for the runtime.
    cues.sort(key=lambda c: (c.start_ms, c.index))
    for i, c in enumerate(cues, 1):
        c.index = i
    return cues


def _lines(block: list[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """A cue's lines with every tag removed, and the same lines with their italics kept. Italics may open on one line
    and close on a later one; each styled line opens and closes its own."""
    plain, styled = [], []
    italic = False
    for ln in block:
        if not italic and "<" not in ln and "{" not in ln:  # most lines: no tags to look for
            if text := ln.strip():
                plain.append(text)
                styled.append(text)
            continue
        text = _TAGS.sub("", ln).strip()
        if not text:
            # a line of tags only can still switch italics on or off
            for m in _ITALIC.finditer(ln):
                italic = (m.group(1) == "") if m.group(2) is None else m.group(2) == "1"
            continue
        out, pos, on = [], 0, italic
        if on:
            out.append("<i>")
        for m in _ITALIC.finditer(ln):
            out.append(_TAGS.sub("", ln[pos:m.start()]))
            want = (m.group(1) == "") if m.group(2) is None else m.group(2) == "1"
            if want != on:
                out.append("<i>" if want else "</i>")
                on = want
            pos = m.end()
        out.append(_TAGS.sub("", ln[pos:]))
        italic = on
        if on:
            out.append("</i>")
        line = "".join(out).strip()
        line = re.sub(r"<i>(\s*)</i>", r"\1", line)
        plain.append(text)
        styled.append(line)
    return tuple(plain), tuple(styled)


def write_srt(cues: list[Cue], path: str | Path, width: int = 42) -> None:
    out = []
    for i, cue in enumerate(cues, 1):
        # The cue's own lines (and italics) when it has them: dialogue moved to match the video stays as written
        wrapped = "\n".join(cue.styled or cue.lines) or "\n".join(textwrap.wrap(cue.text, width=width)) or cue.text
        out.append(f"{i}\n{format_time(cue.start_ms)} --> {format_time(cue.end_ms)}\n{wrapped}\n")
    Path(path).write_text("\n".join(out), encoding="utf-8")
