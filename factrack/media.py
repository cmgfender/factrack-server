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
    if side:
        return side[0], f"the subtitle file {side[0].name}"
    workdir = workdir or Path(tempfile.mkdtemp(prefix="factrack-"))
    workdir.mkdir(parents=True, exist_ok=True)
    tag = hashlib.sha1(str(video).encode("utf-8")).hexdigest()[:10]  # two "Pilot.mkv"s mustn't share a cache file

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
