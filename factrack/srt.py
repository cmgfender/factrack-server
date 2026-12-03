"""Minimal SRT reading and writing."""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass
from pathlib import Path

_TIME = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})")  # loose: real files have 00:00:0,500
_TAGS = re.compile(r"<[^>]+>|\{\\[^}]*\}")


@dataclass
class Cue:
    index: int  # 1-based position in the file after cleanup
    start_ms: int
    end_ms: int
    text: str
    lines: tuple[str, ...] = ()  # original line breaks, tags removed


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
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    return parse_srt(text)


def parse_srt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    for block in blocks:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        timing_i = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if timing_i is None:
            continue
        start_s, end_s = lines[timing_i].split("-->", 1)
        raw = tuple(l for l in (_TAGS.sub("", ln).strip() for ln in lines[timing_i + 1 :]) if l)
        body = " ".join(raw)
        if not body:
            continue
        try:
            start, end = parse_time(start_s), parse_time(end_s)
        except ValueError:
            continue  # one broken line (often an ad tacked on at the end) never costs the whole file
        cues.append(Cue(len(cues) + 1, start, end, body, raw))
    # In time order, numbered again: a stray line out of place (an ad at 0:00:00 at the end of the file) must not
    # end up last, where it would pass for the runtime.
    cues.sort(key=lambda c: (c.start_ms, c.index))
    for i, c in enumerate(cues, 1):
        c.index = i
    return cues


def write_srt(cues: list[Cue], path: str | Path, width: int = 42) -> None:
    out = []
    for i, cue in enumerate(cues, 1):
        wrapped = "\n".join(textwrap.wrap(cue.text, width=width)) or cue.text
        out.append(f"{i}\n{format_time(cue.start_ms)} --> {format_time(cue.end_ms)}\n{wrapped}\n")
    Path(path).write_text("\n".join(out), encoding="utf-8")
