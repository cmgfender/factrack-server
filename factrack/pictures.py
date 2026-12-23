"""Time facts to a copy whose only subtitles are pictures (PGS from a Blu-ray, VobSub from a DVD).

Factrack can't read the words in them, but the file says when each line appears. The community's facts carry the
times of the lines around them, so when nearly all of those times are there, at one speed and one offset, the copy
is the same cut and every fact has a place. Anything less is refused: a fact at the wrong moment is worse than none.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from . import client
from .client import CUT_SLACK_AFTER_MS, CUT_SLACK_BEFORE_MS
from .media import EXTRACT_TIMEOUT_S, IMAGE_CODECS, _is_english, _subtitle_streams, dialogue_stream
from .track import write_replacing

CLEAR_BYTES = 64          # a PGS packet that only clears the screen is a few dozen bytes
WHERE = "the times of the video's picture subtitles"


def picture_streams(video: Path) -> list[int]:
    """The video's own English (or untagged) picture subtitle tracks, English first."""
    found = []
    for s in _subtitle_streams(video):
        if s.get("codec_name") not in IMAGE_CODECS:
            continue
        tags = {k.lower(): str(v).lower() for k, v in (s.get("tags") or {}).items()}
        if not dialogue_stream(s.get("disposition") or {}, tags.get("title", ""), video.stem):
            continue
        lang = tags.get("language", "und")
        if _is_english(lang) or lang in ("und", ""):
            found.append((not _is_english(lang), s["index"]))
    return [index for _, index in sorted(found)]


def _start_ms(video: Path) -> int:
    """Where the file's clock starts. Players count from there: a disc's .m2ts often starts minutes in."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time", "-of", "csv=p=0", str(video)],
                         capture_output=True, text=True, timeout=120, check=True)
    try:
        return round(float(out.stdout.strip()) * 1000)
    except (ValueError, OverflowError):
        return 0


def read_line_times(video: Path, indexes: list[int]) -> list[list[int]]:
    """When each line of these tracks appears (ms from the start), all in one pass: it reads the whole file."""
    zero = _start_ms(video)
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries",
                          "packet=stream_index,pts_time,size", "-of", "json", str(video)],
                         capture_output=True, text=True, timeout=EXTRACT_TIMEOUT_S, check=True)
    times: dict[int, set[int]] = {i: set() for i in indexes}
    for p in json.loads(out.stdout).get("packets") or []:
        try:
            if p["stream_index"] in times and int(p.get("size", CLEAR_BYTES + 1)) > CLEAR_BYTES:
                times[p["stream_index"]].add(round(float(p["pts_time"]) * 1000) - zero)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return [sorted(t for t in times[i] if t >= 0) for i in indexes]


def _saved_at(video: Path, folder: Path) -> Path:
    # By size and time saved, not by name: a renamed or moved file needn't be read again.
    st = video.stat()
    return folder / (hashlib.sha256(f"{st.st_size}-{st.st_mtime_ns}".encode()).hexdigest()[:32] + ".json")


def line_times(video: Path, folder: Path, read: bool = False, progress=None) -> list[list[int]] | None:
    """The line times of each of the video's picture tracks, kept in `folder` once read. None when they haven't been
    read and `read` is off (a page or an app asking must never wait for a whole film to be read), or can't be."""
    try:
        path = _saved_at(video, folder)
    except OSError:
        return None
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, list) and all(isinstance(t, list) and all(type(ms) is int for ms in t) for t in saved):
            return saved
    except (OSError, ValueError):
        pass
    if not read or not shutil.which("ffprobe"):
        return None
    indexes = picture_streams(video)
    if not indexes:
        return None
    if progress:
        try:
            gb = video.stat().st_size / 1e9
        except OSError:
            gb = 0
        progress("Checking when the picture subtitles inside the video appear" + (f" ({gb:.0f} GB)" if gb >= 1 else "")
                 + ". Large files take a few minutes, only the first time")
    try:
        times = [t for t in read_line_times(video, indexes) if t]
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not times:
        return None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        write_replacing(path, json.dumps(times))
    except OSError:
        pass  # read again next time
    return times


def fit(track: dict, lines: list[dict], times: list[list[int]], length_ms: int | None,
        runtime_ms: int | None) -> tuple[dict, dict] | None:
    """`track` moved to the copy these times are from, or None when they don't clearly match. `lines`: every fact of
    the title, shown or not (each one's lines are evidence). A fact is placed only where the copy has its lines, and
    those of the facts beside it; the rest are hidden, since a scene there may be cut or added."""
    evidence = sorted((n for n in lines if client.usable(n)), key=lambda n: (n["start_ms"], n["id"]))
    for starts in times:
        cues = [{"start_ms": ms, "end_ms": ms + 1500, "text": "\u25a1"} for ms in starts]
        found = client._timing_fit(evidence, cues) or client._timing_fit(evidence, cues, client._WIDE_LEAD_MS)
        if not found:
            continue
        speed, shift, agreed, count = found
        if not length_ms:
            continue
        # Another film can share a clock by chance. It rarely has the same length too.
        end = max([int((runtime_ms or 0) * speed), *(int(ref * speed) for ref in agreed)]) + shift
        if not -CUT_SLACK_AFTER_MS <= length_ms - end <= CUT_SLACK_BEFORE_MS:
            continue
        return _placed(track, evidence, speed, shift, agreed, count)
    return None


def _refs(note: dict) -> list[int]:
    anchor = client._dict(note.get("anchor"))
    return [line["cue_start_ms"] for line in [anchor, *client._list(anchor.get("near"))]
            if isinstance(line, dict) and client._cue_time(line.get("cue_start_ms"))]


def _placed(track: dict, evidence: list[dict], speed: float, shift: int, agreed: dict, count: int) -> tuple[dict, dict]:
    seen = [(n["start_ms"], refs, sum(r in agreed for r in refs)) for n in evidence if (refs := _refs(n))]
    kept, hidden = [], []
    for n in sorted(track.get("notes") or [], key=lambda n: (n["start_ms"], n["id"])):
        # The facts around it count too: after a scene that was added or cut, a line or two still meet by chance.
        at = bisect.bisect_left(seen, n["start_ms"], key=lambda s: s[0])
        near = seen[max(0, at - 2):at] + [s for s in seen[at:at + 6] if s[0] == n["start_ms"]][:1]
        near += [s for s in seen[at:] if s[0] > n["start_ms"]][:2]
        refs = _refs(n)
        sure = sum(hits for _, _, hits in near) * 10 >= sum(len(r) for _, r, _ in near) * 7
        if refs:
            sure = sure and sum(r in agreed for r in refs) * 2 >= len(refs)
        else:
            sure = sure and bool(seen) and seen[0][0] < n["start_ms"] < seen[-1][0]
        if not sure:
            hidden.append(n["id"])
            continue
        ref = client._dict(n.get("anchor")).get("cue_start_ms")
        kept.append(dict(n, start_ms=max(0, int(n["start_ms"] * speed) + agreed.get(ref, shift)),
                         duration_ms=max(1, int(n["duration_ms"] * speed)), sync={"method": "timing"}))
    out = {k: v for k, v in track.items() if k != "editions"}  # its maps start from the reference's clock
    out["notes"] = kept
    return out, {"notes": len(kept), "anchored": 0, "hidden": hidden, "speed": round(speed, 4),
                 "timing_matches": count, "pictures": True}
