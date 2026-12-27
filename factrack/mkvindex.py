"""Read a subtitle track of an .mkv through the file's own index (Cues) instead of reading the whole video.

mkvmerge and ffmpeg index every subtitle line: where in the file it is, and when it shows. A film's dialogue is then
some fifteen hundred small reads, seconds instead of the minutes 40 GB takes. An index may also be partial, and a missing
line would never be noticed, so it is only trusted when it holds exactly as many lines as the file says the track has
(the NUMBER_OF_FRAMES tag). Anything else, or anything unexpected in the file, is None: the caller reads it all.
"""
from __future__ import annotations

import os
import re
import zlib
from pathlib import Path
from typing import BinaryIO, Iterator, NamedTuple

SEGMENT, SEEK_HEAD, INFO, TRACKS, CLUSTER, CUES, TAGS = (0x18538067, 0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1F43B675,
                                                         0x1C53BB6B, 0x1254C367)
VOID = 0xEC            # room left empty: a file may have several
MAX_PART = 64 << 20   # an index or a header bigger than this isn't one
MAX_LINES = 50_000
MAX_LINE = 4 << 20    # one subtitle picture
HEAD = 4096           # read at each line: holds a whole line of text


class Line(NamedTuple):
    start_ms: int
    end_ms: int | None
    size: int         # of the line as stored
    text: str | None  # only when asked for


class _Odd(Exception):
    """Not a file this can read."""


def _vint(b: bytes, at: int, keep: bool = False) -> tuple[int, int, bool]:
    """(value, where it ends, whether it is the "unknown size" value)."""
    if at >= len(b) or not b[at]:
        raise _Odd
    n = 9 - b[at].bit_length()
    if at + n > len(b):
        raise _Odd
    v = int.from_bytes(b[at:at + n], "big")
    bare = v & ((1 << 7 * n) - 1)
    return (v if keep else bare), at + n, bare == (1 << 7 * n) - 1


def _children(b: bytes) -> Iterator[tuple[int, bytes]]:
    at = 0
    while at < len(b):
        kind, at, _ = _vint(b, at, keep=True)
        size, at, unknown = _vint(b, at)
        if unknown or at + size > len(b):
            raise _Odd
        yield kind, b[at:at + size]
        at += size


def _uint(b: bytes) -> int:
    if len(b) > 8:
        raise _Odd
    return int.from_bytes(b, "big")


def _first(b: bytes, kind: int) -> bytes | None:
    return next((v for k, v in _children(b) if k == kind), None)


def _head(f: BinaryIO, at: int) -> tuple[int, int, int | None]:
    """(kind, where its content starts, its size or None) of the element at `at`."""
    f.seek(at)
    b = f.read(12)
    kind, i, _ = _vint(b, 0, keep=True)
    size, i, unknown = _vint(b, i)
    return kind, at + i, None if unknown else size


def _part(f: BinaryIO, at: int, kind: int) -> bytes:
    got, start, size = _head(f, at)
    if got != kind or size is None or size > MAX_PART:
        raise _Odd
    f.seek(start)
    b = f.read(size)
    if len(b) != size:
        raise _Odd
    return b


def _parts(f: BinaryIO) -> tuple[int, dict[int, bytes]]:
    """(where the segment's content starts, its header, tracks, index and tags)."""
    kind, start, size = _head(f, 0)
    if kind != 0x1A45DFA3 or size is None:
        raise _Odd
    kind, base, _ = _head(f, start + size)
    if kind != SEGMENT:
        raise _Odd
    where: dict[int, int] = {}
    at, heads = base, []
    for _ in range(50):  # what stands before the video itself
        kind, start, size = _head(f, at)
        if kind == CLUSTER or size is None:
            break
        if kind == SEEK_HEAD:
            heads.append(at)
        elif kind in where and kind != VOID:
            raise _Odd
        else:
            where[kind] = at
        at = start + size
        if INFO in where and TRACKS in where and heads:
            break
    for n, at in enumerate(heads):
        if n > 4:
            break
        for kind, seek in _children(_part(f, at, SEEK_HEAD)):
            if kind != 0x4DBB:
                continue
            target, pos = _first(seek, 0x53AB), _first(seek, 0x53AC)
            if target is None or pos is None:
                continue
            if _uint(target) == SEEK_HEAD:
                heads.append(base + _uint(pos))
            else:
                where.setdefault(_uint(target), base + _uint(pos))
    return base, {kind: _part(f, where[kind], kind) for kind in (INFO, TRACKS, CUES, TAGS) if kind in where}


class _Track(NamedTuple):
    number: int
    uid: int
    codec: str
    packed: str | None  # "zlib", or None
    prefix: bytes       # bytes left out of every line, to put back


def _subtitle_tracks(b: bytes) -> list[_Track | None]:
    """In file order; None for one this can't read."""
    out: list[_Track | None] = []
    for kind, entry in _children(b):
        if kind != 0xAE:
            continue
        got = dict(_children(entry))
        if _uint(got.get(0x83, b"")) != 0x11:
            continue
        packed, prefix, odd = None, b"", 0x23314F in got  # (a track with a clock of its own)
        encodings = [v for k, v in _children(got.get(0x6D80, b"")) if k == 0x6240]
        for enc in encodings:
            e = dict(_children(enc))
            how = dict(_children(e.get(0x5034, b"")))
            algo = _uint(how.get(0x4254, b""))
            if len(encodings) > 1 or _uint(e.get(0x5033, b"")) or _uint(e.get(0x5032, b"\1")) != 1 or algo not in (0, 3):
                odd = True
            elif algo == 0:
                packed = "zlib"
            else:
                prefix = how.get(0x4255, b"")
        out.append(None if odd else _Track(_uint(got.get(0xD7, b"")), _uint(got.get(0x73C5, b"")),
                                           got.get(0x86, b"").rstrip(b"\0").decode("ascii", "replace"), packed, prefix))
    return out


def _counts(b: bytes) -> dict[int, int]:
    """How many lines the file says each track has, by the track's uid."""
    out: dict[int, int] = {}
    for kind, tag in _children(b):
        if kind != 0x7373:
            continue
        uids = [_uint(v) for k, v in _children(_first(tag, 0x63C0) or b"") if k == 0x63C5]
        for k, simple in _children(tag):
            if k == 0x67C8 and _first(simple, 0x45A3) == b"NUMBER_OF_FRAMES":
                n = (_first(simple, 0x4487) or b"").rstrip(b"\0")
                if n.isdigit() and len(n) < 10:
                    out.update({u: int(n) for u in uids})
    return out


def _payload(f: BinaryIO, at: int, track: _Track, whole: bool) -> tuple[int, bytes, int | None]:
    """(size, content when `whole`, duration in ticks) of the line at `at`."""
    f.seek(at)
    b = f.read(HEAD)
    kind, i, _ = _vint(b, 0, keep=True)
    size, i, unknown = _vint(b, i)
    if unknown or size > MAX_LINE or kind not in (0xA0, 0xA3):
        raise _Odd
    lasts = None
    if whole and i + size > len(b):
        b += f.read(i + size - len(b))
        if len(b) < i + size:
            raise _Odd
    if kind == 0xA0:  # a group: the line, and how long it shows
        end = i + size
        if whole:
            group = b[i:end]
            if (d := _first(group, 0x9B)) is not None:
                lasts = _uint(d)
            block = _first(group, 0xA1)
            if block is None:
                raise _Odd
            b, i, size = block, 0, len(block)
        else:
            while True:
                kind, i, _ = _vint(b, i, keep=True)
                size, i, unknown = _vint(b, i)
                if unknown or i + size > end:
                    raise _Odd
                if kind == 0xA1:
                    break
                i += size
    number, j, _ = _vint(b, i)
    if number != track.number or j + 3 > len(b) or b[j + 2] & 0x06:  # another track's, or several lines in one
        raise _Odd
    j += 3
    n = size - (j - i)
    if n < 0:
        raise _Odd
    if not whole:
        return n + len(track.prefix), b"", lasts
    data = b[j:i + size]
    if track.packed:
        unpack = zlib.decompressobj()
        data = unpack.decompress(data, MAX_LINE)
        if not unpack.eof:
            raise _Odd
    return n + len(track.prefix), track.prefix + data, lasts


def _plain(data: bytes, codec: str) -> str:
    text = data.rstrip(b"\0").decode("utf-8")
    if codec == "S_TEXT/UTF8":
        return text
    fields = text.split(",", 8)  # ReadOrder, Layer, Style, Name, three margins, Effect, Text
    if len(fields) != 9:
        raise _Odd
    text = "" if re.search(r"\{[^}]*\\p[1-9]", fields[8]) else fields[8]  # (\p: a drawing)
    text = re.sub(r"\{[^}]*\\i([01])[^}]*\}", lambda m: "<i>" if m[1] == "1" else "</i>", text)
    text = re.sub(r"\{[^}]*\}", "", text)
    return re.sub(r"\\[Nn]", "\n", text).replace("\\h", " ")


def lines(video: Path, nth: int, count: int, text: bool = False) -> list[Line] | None:
    """Every line of the video's `nth` subtitle track (of `count`), from its index. None when that can't be trusted."""
    if video.suffix.lower() not in (".mkv", ".mk3d"):
        return None
    try:
        with open(video, "rb") as f:
            if hasattr(os, "posix_fadvise"):  # small reads all over the file: don't fetch what follows each one
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_RANDOM)
            return _lines(f, nth, count, text)
    except (_Odd, OSError, ValueError, zlib.error, OverflowError, MemoryError):
        return None


def _lines(f: BinaryIO, nth: int, count: int, text: bool) -> list[Line] | None:
    base, parts = _parts(f)
    if not all(k in parts for k in (INFO, TRACKS, CUES, TAGS)):
        return None
    tracks = _subtitle_tracks(parts[TRACKS])
    track = tracks[nth] if len(tracks) == count and 0 <= nth < count else None
    if track is None or (text and track.codec not in ("S_TEXT/UTF8", "S_TEXT/ASS", "S_TEXT/SSA", "S_ASS", "S_SSA")):
        return None
    if sum(t is not None and t.number == track.number for t in tracks) != 1:
        return None
    tick = _uint(_first(parts[INFO], 0x2AD7B1) or (1_000_000).to_bytes(3, "big"))
    found: dict[tuple[int, int], tuple[int, int | None]] = {}
    for kind, point in _children(parts[CUES]):
        if kind != 0xBB:
            continue
        time = None
        for k, v in _children(point):
            if k == 0xB3:
                time = _uint(v)
            elif k == 0xB7:
                at = dict(_children(v))
                if _uint(at.get(0xF7, b"")) == track.number:
                    if time is None or 0xF1 not in at or 0xF0 not in at:
                        return None
                    found[_uint(at[0xF1]), _uint(at[0xF0])] = (time, _uint(at[0xB2]) if 0xB2 in at else None)
    said = _counts(parts[TAGS]).get(track.uid)
    if not found or len(found) != said or said > MAX_LINES:
        return None
    out, clusters = [], {}
    for (cluster, relative), (time, lasts) in sorted(found.items()):
        if cluster not in clusters:
            kind, start, _ = _head(f, base + cluster)
            if kind != CLUSTER:
                return None
            clusters[cluster] = start
        size, data, shown = _payload(f, clusters[cluster] + relative, track, text)
        lasts = shown if shown is not None else lasts
        start = round(time * tick / 1e6)
        out.append(Line(start, None if lasts is None else round((time + lasts) * tick / 1e6), size,
                        _plain(data, track.codec) if text else None))
    return sorted(out, key=lambda x: x.start_ms)
