"""Find the dialogue subtitles for a video: a sidecar file, or a text track inside the file."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ENGLISH = {"en", "eng", "english"}
TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
SKIP_TAGS = {"forced", "zxx"}
VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".ts", ".webm"}


class NoSubtitles(Exception):
    pass


def sidecar_candidates(video: Path) -> list[Path]:
    """Sidecar .srt files for this video, best first (English, then untagged; never forced or trivia)."""
    found = []
    for p in video.parent.glob(f"{glob_escape(video.stem)}*.srt"):
        tags = [t.lower() for t in p.name[len(video.stem):].split(".") if t and t.lower() != "srt"]
        if SKIP_TAGS & set(tags) or _written_by_factrack(p):
            continue
        rank = 0 if ENGLISH & set(tags) else 1 if not tags else 2
        if rank < 2:
            found.append((rank, "sdh" in tags or "cc" in tags, p.name, p))
    for sub in ("subs", "subtitles", "Subs", "Subtitles"):
        d = video.parent / sub
        if d.is_dir():
            for p in d.glob("*.srt"):
                tags = {t.lower() for t in p.stem.split(".")}
                if ENGLISH & tags and not SKIP_TAGS & tags:
                    found.append((3, False, p.name, p))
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
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "s", "-show_streams", "-of", "json", str(video)],
        capture_output=True, text=True,
    )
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
        s["_rank"] = 0 if lang in ENGLISH else 1 if lang in ("und", "") else 2
        if s["_rank"] < 2:
            usable.append(s)
    return sorted(usable, key=lambda s: (s["_rank"], s["index"]))


def extract_stream(video: Path, stream_index: int, dest: Path) -> Path:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(video), "-map", f"0:{stream_index}", "-f", "srt", str(dest)],
        check=True,
    )
    return dest


def find_subtitles(video: Path, workdir: Path | None = None) -> tuple[Path, str]:
    """Return (path to an .srt with the dialogue, description of where it came from)."""
    side = sidecar_candidates(video)
    if side:
        return side[0], f"sidecar {side[0].name}"
    streams = embedded_text_streams(video)
    if streams:
        s = streams[0]
        workdir = workdir or Path(tempfile.mkdtemp(prefix="factrack-"))
        workdir.mkdir(parents=True, exist_ok=True)
        dest = workdir / f"{video.stem}.extracted.srt"
        extract_stream(video, s["index"], dest)
        lang = (s.get("tags") or {}).get("language", "und")
        return dest, f"embedded track #{s['index']} ({s['codec_name']}, {lang})"
    raise NoSubtitles(
        f"No English text subtitles found for {video.name}. "
        "Add an .srt next to it (image-based PGS subtitles can't be read yet)."
    )
