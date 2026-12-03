"""Find the dialogue subtitles for a video: a sidecar file, or a text track inside the file."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import threading
import tempfile
from pathlib import Path

ENGLISH = {"en", "eng", "english"}
TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
SKIP_TAGS = {"forced", "zxx", "mis", "factrack"}  # forced: only foreign-language bits; zxx/mis: Factrack's own tracks


def _is_english(tag: str) -> bool:
    return any(part in ENGLISH for part in re.split(r"[-_ ]", tag))  # en, eng, en-US, en_GB, 2_English
VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".ts", ".webm"}


class NoSubtitles(Exception):
    pass


def sidecar_candidates(video: Path, ext: str = "srt") -> list[Path]:
    """Sidecar subtitle files for this video, best first (English, then untagged; never forced or trivia)."""
    found = []
    for p in video.parent.glob(f"{glob_escape(video.stem)}*.{ext}"):
        if p.name[len(video.stem)] != ".":  # "Aliens.en.srt" is not a subtitle for "Alien.mkv"
            continue
        tags = [t.lower() for t in p.name[len(video.stem):].split(".") if t and t.lower() != ext]
        if SKIP_TAGS & set(tags) or _written_by_factrack(p):
            continue
        rank = 0 if any(_is_english(t) for t in tags) else 1 if not tags or set(tags) <= {"sdh", "cc", "hi"} else 2
        if rank < 2:
            found.append((rank, bool({"sdh", "cc", "hi"} & set(tags)), p.name, p))
    seen = set()
    for sub in ("subs", "subtitles", "Subs", "Subtitles"):
        d = video.parent / sub
        for folder in (d / video.stem, d):  # Subs/<episode>/2_English.srt (TV releases), or Subs/2_English.srt
            if not folder.is_dir() or folder.resolve() in seen:
                continue
            seen.add(folder.resolve())
            for p in folder.glob(f"*.{ext}"):
                tags = {t.lower() for t in p.stem.split(".")}
                if any(_is_english(t) for t in tags) and not SKIP_TAGS & tags and not _written_by_factrack(p):
                    found.append((3 if folder == d else 2.5, bool({"sdh", "cc", "hi"} & tags), p.name, p))
    return [f[-1] for f in sorted(found)]


def _written_by_factrack(p: Path) -> bool:
    """Our own trivia/combined tracks must never be mistaken for the film's dialogue."""
    try:
        with p.open("rb") as f:
            return "\u24d8".encode() in f.read(65536)
    except OSError:
        return False


def glob_escape(s: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", s)


def embedded_text_streams(video: Path) -> list[dict]:
    if not shutil.which("ffprobe"):
        return []
    try:  # a sleeping network drive can hang a read: give up rather than hold the queue forever
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "s", "-show_streams", "-of", "json", str(video)],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    streams = json.loads(out.stdout or "{}").get("streams", [])
    usable = []
    for s in streams:
        if s.get("codec_name") not in TEXT_CODECS:
            continue
        tags = {k.lower(): str(v).lower() for k, v in (s.get("tags") or {}).items()}
        disp = s.get("disposition") or {}
        if disp.get("forced") or "forced" in tags.get("title", "") or "trivia" in tags.get("title", ""):
            continue
        lang = tags.get("language", "und")
        s["_rank"] = 0 if _is_english(lang) else 1 if lang in ("und", "") else 2
        if s["_rank"] < 2:
            usable.append(s)
    return sorted(usable, key=lambda s: (s["_rank"], s["index"]))


IMAGE_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}
EXTRACT_TIMEOUT_S = 45 * 60  # a 70 GB remux read at a slow array's 50 MB/s takes about 25 minutes


def video_duration_ms(video: Path) -> int | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(video)],
                             capture_output=True, text=True, timeout=60)
        return int(float(json.loads(out.stdout or "{}")["format"]["duration"]) * 1000)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def extract_stream(video: Path, stream_index: int, dest: Path, progress=None,
                   timeout_s: int = EXTRACT_TIMEOUT_S) -> Path:
    """Copy one embedded text subtitle track out as SubRip. ffmpeg has to read the whole file to do it, so this
    reports how far it has got (progress(percent)) and gives up after timeout_s instead of hanging forever."""
    total = video_duration_ms(video) if progress else None
    cmd = ["ffmpeg", "-v", "error", "-nostats", "-progress", "pipe:1", "-y", "-i", str(video),
           "-map", f"0:{stream_index}", "-f", "srt", str(dest)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    timed_out = []
    timer = threading.Timer(timeout_s, lambda: (timed_out.append(True), proc.kill()))
    timer.start()
    last = -5
    try:
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            if key == "out_time_us" and total and value.isdigit():
                pct = min(99, int(value) // 1000 * 100 // total)
                if pct >= last + 5:  # every 5%, so the log stays readable
                    last = pct
                    progress(pct)
        err = proc.stderr.read()
        code = proc.wait()
    finally:
        timer.cancel()
    if timed_out:
        raise subprocess.TimeoutExpired(cmd, timeout_s)
    if code != 0:
        raise subprocess.CalledProcessError(code, cmd, stderr=err)
    return dest


def find_subtitles(video: Path, workdir: Path | None = None, progress=None) -> tuple[Path, str]:
    """Return (path to an .srt with the dialogue, description of where it came from). `progress(message)` hears
    about slow steps, such as reading a subtitle track out of a large video file."""
    side = sidecar_candidates(video)
    workdir = workdir or Path(tempfile.mkdtemp(prefix="factrack-"))
    workdir.mkdir(parents=True, exist_ok=True)
    tag = hashlib.sha1(str(video).encode("utf-8")).hexdigest()[:10]  # two "Pilot.mkv"s mustn't share a cache file
    if side:
        return match_to_video(side[0], video, workdir, tag, progress)

    def cached(dest: Path, source: Path, make) -> Path:
        try:  # reuse an earlier conversion of this same file (reading a whole film over the network is slow)
            fresh = dest.exists() and dest.stat().st_size > 0 and dest.stat().st_mtime >= source.stat().st_mtime
        except OSError:
            fresh = False
        if not fresh:
            part = dest.with_name(dest.name + ".part")  # only a finished file gets the real name: a restart
            try:                                        # halfway must not leave half the dialogue cached
                make(part)
                part.replace(dest)
            except subprocess.TimeoutExpired as e:
                part.unlink(missing_ok=True)
                raise NoSubtitles(f"Reading the subtitles inside {source.name} took over {e.timeout // 60} minutes, so "
                                  "Factrack stopped. Put an .srt next to the video, or let Plex download one.") from e
            except (subprocess.CalledProcessError, OSError) as e:  # unreadable file: try the next option
                part.unlink(missing_ok=True)
                raise NoSubtitles(f"Couldn't read subtitles from {source.name}: {e}") from e
        return dest

    if shutil.which("ffmpeg"):  # other sidecar formats Plex supports: convert them
        for ext in ("ass", "ssa", "vtt"):
            other = sidecar_candidates(video, ext)
            if other:
                try:
                    dest = cached(workdir / f"{video.stem}.{tag}.{ext}.srt", other[0],
                              lambda d, src=other[0]: subprocess.run(
                                  ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-f", "srt", str(d)], check=True, timeout=300))
                    return dest, f"the subtitle file {other[0].name}"
                except NoSubtitles:
                    continue
    streams = embedded_text_streams(video)
    if streams:
        s = streams[0]
        try:
            gb = video.stat().st_size / 1e9
        except OSError:
            gb = 0
        size = f" ({gb:.0f} GB)" if gb >= 1 else ""
        say = progress or (lambda m: None)
        dest = cached(workdir / f"{video.stem}.{tag}.{s['index']}.extracted.srt", video,
                      lambda d: (say(f"Reading the subtitles inside the video file{size}. Large files take a few "
                                     "minutes, only the first time"),
                                 extract_stream(video, s["index"], d, lambda pct: say(
                                     f"Reading the subtitles inside the video file{size}: {pct}%")))[1])
        lang = (s.get("tags") or {}).get("language", "und")
        return dest, f"the subtitles inside the video (track {s['index']}, {lang})"
    raise NoSubtitles(
        f"No English text subtitles found for {video.name}. "
        "Add an .srt next to it (image-based PGS subtitles can't be read yet)."
    )


# A subtitle file someone put next to a video is often from another release of the same title (a TV broadcast
# instead of the Blu-ray, say): same words, different times. Notes timed on it then land at the wrong moment while
# Factrack says they fit. The video's own subtitles show when each line really appears, even when they are images
# Factrack can't read, so the file's times are checked against them and moved to match.
MATCH_WINDOW_MS = 300        # a file line and a video line this close together are the same line
MATCH_SEARCH_MS = 5 * 60_000  # the largest difference looked for (a cold open or a recap left out)
MATCH_MIN_SHARE = 0.4        # at least this share of the file's lines must meet a video line to trust the fit
MATCH_IGNORE_MS = 400        # closer than this everywhere: leave the file as it is


def reference_stream(video: Path) -> dict | None:
    """The video's own English (or untagged) subtitle track, text or image, for its timing only."""
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_streams", "-of", "json",
                              str(video)], capture_output=True, text=True, timeout=120, check=False)
        streams = json.loads(out.stdout or "{}").get("streams", []) if out.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    usable = []
    for s in streams:
        if s.get("codec_name") not in TEXT_CODECS | IMAGE_CODECS:
            continue
        tags = {k.lower(): str(v).lower() for k, v in (s.get("tags") or {}).items()}
        if (s.get("disposition") or {}).get("forced") or "forced" in tags.get("title", "") \
                or "trivia" in tags.get("title", ""):
            continue
        lang = tags.get("language", "und")
        rank = 0 if _is_english(lang) else 1 if lang in ("und", "") else 2
        if rank < 2:
            usable.append((rank, s["index"], s))
    return min(usable, key=lambda t: t[:2])[2] if usable else None


def stream_start_times(video: Path, index: int, image: bool = True, timeout_s: int = EXTRACT_TIMEOUT_S) -> list[int]:
    """When each line of one subtitle track appears (ms). Image subtitles also have an empty "clear" packet per
    line; those are left out by size where the size is known, and the matching below tolerates the rest."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", str(index), "-show_entries",
                          "packet=pts_time,size", "-of", "csv=p=0", str(video)],
                         capture_output=True, text=True, timeout=timeout_s, check=True)
    times = []
    for line in out.stdout.splitlines():
        parts = line.strip().split(",")
        try:
            t = float(parts[0])
        except (ValueError, IndexError):
            continue
        size = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdigit() else None
        if not image or size is None or size > 64:  # a PGS "clear the screen" packet is a few dozen bytes
            times.append(round(t * 1000))
    return sorted(times)


def fit_times(file_ms: list[int], video_ms: list[int]) -> tuple[float, float, float] | None:
    """How to move the file's times to the video's: (shift_ms, rate, share matched), so that a line at t belongs
    at shift_ms + rate * t. None when they can't be lined up."""
    import bisect
    from collections import Counter
    if len(file_ms) < 20 or len(video_ms) < 20:
        return None
    bins: Counter = Counter()
    for c in file_ms:  # every difference between a file line and a nearby video line; the true one repeats
        lo = bisect.bisect_left(video_ms, c - MATCH_SEARCH_MS)
        hi = bisect.bisect_right(video_ms, c + MATCH_SEARCH_MS)
        for r in video_ms[lo:hi]:
            bins[(r - c) // 200] += 1
    if not bins:
        return None
    best = max(bins, key=lambda b: bins[b] + bins[b - 1] + bins[b + 1])
    shift, rate = best * 200 + 100.0, 1.0

    def pairs(window: int) -> list[tuple[int, int]]:
        got = []
        for c in file_ms:
            want = shift + rate * c
            i = bisect.bisect_left(video_ms, want)
            near = [video_ms[j] for j in (i - 1, i) if 0 <= j < len(video_ms)]
            r = min(near, key=lambda v: abs(v - want))
            if abs(r - want) <= window:
                got.append((c, r))
        return got

    for window in (2000, 1000, MATCH_WINDOW_MS):  # a straight line through the matches, tighter each time
        got = pairs(window)
        if len(got) < 10:
            return None
        n = len(got)
        mx = sum(c for c, _ in got) / n
        my = sum(r for _, r in got) / n
        var = sum((c - mx) ** 2 for c, _ in got)
        rate = sum((c - mx) * (r - my) for c, r in got) / var if var else 1.0
        if not 0.9 < rate < 1.1:  # 25 vs 23.976 fps is 4%; anything further is not the same title
            return None
        shift = my - rate * mx
    share = len(pairs(MATCH_WINDOW_MS)) / len(file_ms)
    return (shift, rate, share) if share >= MATCH_MIN_SHARE else None


def match_to_video(sub: Path, video: Path, workdir: Path, tag: str, progress=None) -> tuple[Path, str]:
    """The subtitle file next to a video, its times moved to match the video's own subtitles when they differ."""
    from .srt import format_time, read_srt
    plain = (sub, f"the subtitle file {sub.name}")
    ref = reference_stream(video)
    if ref is None:  # nothing to check against
        return plain
    try:
        stamp = f"{hashlib.sha1(sub.read_bytes()).hexdigest()}-{int(video.stat().st_mtime)}"
    except OSError:
        return plain
    note = workdir / f"{video.stem}.{tag}.timing.json"
    try:
        saved = json.loads(note.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if saved.get("stamp") != stamp:
        say = progress or (lambda m: None)
        say("Checking that the subtitle file's times match the video (only the first time; large files take a "
            "few minutes)")
        try:
            video_ms = stream_start_times(video, ref["index"], ref.get("codec_name") in IMAGE_CODECS)
        except (OSError, subprocess.SubprocessError):
            return plain
        cues = read_srt(sub)
        fit = fit_times([c.start_ms for c in cues], video_ms)
        saved = {"stamp": stamp, "fit": list(fit) if fit else None, "checked": bool(video_ms)}
        try:
            note.write_text(json.dumps(saved), encoding="utf-8")
        except OSError:
            pass
    if not saved.get("checked"):
        return plain
    if not saved.get("fit"):
        return sub, (f"the subtitle file {sub.name}. Its times don't match the video's own subtitles, so notes "
                     "may come at the wrong moment. A subtitle file made for this release fixes that")
    shift, rate, _ = saved["fit"]
    cues = read_srt(sub)
    end = cues[-1].start_ms if cues else 0
    moved = [shift + (rate - 1) * t for t in (0, end)]
    if all(abs(m) < MATCH_IGNORE_MS for m in moved):
        return plain
    dest = workdir / f"{video.stem}.{tag}.matched.srt"
    part = dest.with_name(dest.name + ".part")
    blocks = [f"{i}\n{format_time(shift + rate * c.start_ms)} --> {format_time(shift + rate * c.end_ms)}\n"
              + "\n".join(c.lines or (c.text,)) + "\n"
              for i, c in enumerate((c for c in cues if shift + rate * c.end_ms > 0), 1)]
    part.write_text("\n".join(blocks), encoding="utf-8")
    part.replace(dest)
    a, b = moved
    how = (f"{abs(a) / 1000:.1f} s {'later' if a > 0 else 'earlier'}" if abs(a - b) < 1000 else
           f"{abs(a) / 1000:.0f} to {abs(b) / 1000:.0f} s {'later' if a + b > 0 else 'earlier'}")
    return dest, f"the subtitle file {sub.name}, moved {how} to match the video"
