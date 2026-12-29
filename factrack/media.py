"""Find the dialogue subtitles for a video: a sidecar file, or a text track inside the file."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import tempfile
from contextlib import contextmanager, suppress
from functools import lru_cache
from pathlib import Path

from . import mkvindex
from .client import VIDEO_EXTENSIONS
from .srt import Cue, format_time
from .writing import cannot_write

ENGLISH = {"en", "eng", "english"}
TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
SKIP_TAGS = {"forced", "zxx", "mis", "factrack"}  # forced: only foreign-language bits; zxx/mis: Factrack's own tracks


def _is_english(tag: str) -> bool:
    return any(part in ENGLISH for part in re.split(r"[-_ ]", tag))  # en, eng, en-US, en_GB, 2_English
VIDEO_EXTS = {"." + e for e in VIDEO_EXTENSIONS}  # every video file a folder can hold (SPEC Appendix D)


class NoSubtitles(Exception):
    pass


class UnreadSubtitles(NoSubtitles):
    """There may well be subtitles, but reading them failed: a disk or network share that didn't answer for a moment,
    or a damaged file. Worth another look later, unlike a video that has none."""


def _belongs_to(video: Path):
    """Prefer the longest matching video name. Unnamed shared Subs files need a single owner."""
    stems = None

    def matches(path: Path) -> bool:
        nonlocal stems
        if path.parent.parent != video.parent and path.parent != video.parent:
            return True  # Subs/<title>/...
        if stems is None:
            stems = {video.stem}
            # never a hidden file: a Mac copying to a network share or an exFAT drive leaves "._Movie.mkv" beside
            # each video, which made every title's Subs folder look shared and its subtitles nobody's
            stems.update(p.stem for p in video.parent.iterdir()
                         if p.suffix.lower() in VIDEO_EXTS and not p.name.startswith(".") and p.is_file())
        candidate = path.stem
        while candidate:
            if candidate in stems:
                return candidate == video.stem
            candidate = candidate.rpartition(".")[0]
        return len(stems) == 1

    return matches


_FLAGS = {"sdh", "cc", "hi", "default", "full", "dialogue", "dialog", "subs", "subtitles", "srt", "text"}


_PARTIAL = {"forced", "foreign", "commentary", "commentaries", "trivia"}
_SOME_LINES = {"signs", "sign", "songs", "song", "lyrics", "karaoke"}
_WHOLE = {"full", "dialogue", "dialog"}


def partial_track(name: str, own: str = "") -> bool:
    """A subtitle track (by its file name tail or its title) that isn't the film's dialogue, however it's written.
    Forced subtitles hold only the foreign-language bits: Movie.en.forced.srt, Movie.en-forced.srt, English (Forced),
    4_English_Forced.srt, Foreign Parts Only. A commentary track is someone talking over the film. A "Signs & Songs"
    track (most anime releases carry one beside the full subtitles), lyrics or karaoke holds only the signs on screen
    and the words sung: notes lined up with it landed in the wrong places, and the dialogue + trivia track showed
    hardly any dialogue. "Full Subtitles (with Songs)" is the dialogue. Words of `own`, the title's own name or its
    video's file name, don't count: a downloaded subtitle named after the film Signs, or Foreign Correspondent, is
    that film's dialogue."""
    words = set(re.split(r"[^a-z]+", name.lower())) - set(re.split(r"[^a-z]+", own.lower()))
    return bool(words & _PARTIAL) or bool(words & _SOME_LINES and not words & _WHOLE)


_forced = partial_track


def _subtitle_tag(tag: str) -> bool:
    """A tag a subtitle file has right after its video's name: a language (en, eng, en-US, pt_BR, English), a kind
    (sdh, cc, hi, default) or a number. Anything else there is another title's name: "Alien.Resurrection.en.srt"
    isn't a subtitle for "Alien.mkv" (later tags may be anything: Movie.en.Netflix.srt)."""
    parts = [x for x in re.split(r"[-_ ()]+", tag.lower()) if x]
    return bool(parts) and all(x in _FLAGS or x.isdigit() or _language([x]) is not None for x in parts)


def _any_case(ext: str) -> str:
    """A glob pattern for an extension in any letter case: Movie.en.SRT is as common as .srt on files from Windows
    tools, and Plex, Jellyfin and Emby read it, but a glob on Linux matches case exactly."""
    return "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else c for c in ext)


def sidecar_candidates(video: Path, ext: str = "srt", skip=None) -> list[Path]:
    """Sidecar subtitle files for this video, best first (English, then untagged; never forced or trivia).
    skip(path): files the caller knows are its own (Factrack's receipts), never the film's dialogue."""
    matches = _belongs_to(video)
    found = []
    seen_files = set()

    def new(p: Path) -> bool:  # "Subs" and "subs" are one folder on macOS and Windows: each file once
        key = _identity(p)
        if key in seen_files or (skip and skip(p)):
            return False
        seen_files.add(key)
        return True
    for p in video.parent.glob(f"{glob_escape(video.stem)}*.{_any_case(ext)}"):
        if not matches(p) or p.name[len(video.stem)] != ".":  # "Aliens.en.srt" is not a subtitle for "Alien.mkv"
            continue
        if not p.is_file():  # a folder, a dead link, or a pipe: reading a pipe never ends, and every title waited
            continue
        tags = [t.lower() for t in p.name[len(video.stem):].split(".") if t and t.lower() != ext]
        if SKIP_TAGS & set(tags) or _forced(p.name[len(video.stem):]) or (tags and not _subtitle_tag(tags[0])) \
                or _written_by_factrack(p) or not new(p):
            continue
        # "hi" alone is the language code for Hindi. English hearing-impaired captions carry both tags.
        rank = 0 if any(_is_english(t) for t in tags) else 1 if set(tags) <= {"sdh", "cc"} else 2
        if rank < 2:
            found.append((rank, bool({"sdh", "cc", "hi"} & set(tags)), p.name, p))
    seen = set()
    for sub in ("subs", "subtitles", "Subs", "Subtitles"):
        d = video.parent / sub
        for folder in (d / video.stem, d):
            if not folder.is_dir() or _identity(folder) in seen:
                continue
            seen.add(_identity(folder))
            for p in folder.glob(f"*.{_any_case(ext)}"):
                if p.name.startswith(".") or not p.is_file():  # "._2_English.srt": a Mac's note, not a subtitle
                    continue
                tags = {t.lower() for t in p.stem.split(".")}
                # what the name says after the film's own name: "Signs.2002.en.srt" is the film Signs' dialogue
                tail = p.stem[len(video.stem):] if p.stem.startswith(video.stem) else p.stem
                if matches(p) and any(_is_english(t) for t in tags) and not SKIP_TAGS & tags \
                        and not partial_track(tail, video.stem) \
                        and not _written_by_factrack(p) and new(p):
                    found.append((3 if folder == d else 2.5, bool({"sdh", "cc", "hi"} & tags), p.name, p))
    return [f[-1] for f in sorted(found, key=lambda f: f[:3])]


VIEWER_EXTS = ("srt", "ass", "ssa", "vtt")
_LANGUAGE_NAMES = {"english": "en", "spanish": "es", "french": "fr", "german": "de", "italian": "it",
                   "portuguese": "pt", "dutch": "nl", "swedish": "sv", "danish": "da", "finnish": "fi",
                   "norwegian": "no", "russian": "ru", "chinese": "zh", "japanese": "ja", "korean": "ko",
                   "polish": "pl", "czech": "cs", "greek": "el", "hebrew": "he", "hungarian": "hu", "turkish": "tr",
                   "arabic": "ar", "hindi": "hi", "thai": "th", "vietnamese": "vi", "indonesian": "id",
                   "romanian": "ro", "ukrainian": "uk"}
_NOT_LANGUAGE = {"sdh", "cc", "hi", "forced", "default", "full", "signs", "songs"}


_LANGUAGE_CODES = {*_LANGUAGE_NAMES.values(), *"spa fre fra ger deu ita por dut nld swe dan fin nor nob rus chi zho jpn kor pol "
                   "cze ces gre ell heb hun tur ara hin tha vie ind rum ron ukr".split()} - {"en"}


def named_otherwise(video: Path, skip=None) -> Path | None:
    """A subtitle file in the video's folder whose name fits none of its videos: Heat.1995.BluRay.srt beside
    Heat (1995).mkv, as it was downloaded. It isn't used, as it may well be for another copy or another film, but
    "Add an .srt next to it" is no help to someone who sees one there. With several videos in the folder, only one that
    names the same episode."""
    number = lambda s: (m := re.search(r"s(\d{1,3})[ ._-]?e(\d{1,4})(?!\d)", s, re.I)) and (int(m[1]), int(m[2]))  # noqa: E731
    try:
        files = [p for p in video.parent.iterdir() if not p.name.startswith(".")]
        stems = {p.stem for p in files if p.suffix.lower() in VIDEO_EXTS and p.is_file()}
        found = []
        for p in files:
            last = re.split(r"[._ -]", p.stem.lower())[-1]
            if (p.suffix.lower().lstrip(".") not in VIEWER_EXTS or any(p.name.startswith(s + ".") for s in stems)
                    or len(stems) > 1 and (not number(p.stem) or number(p.stem) != number(video.stem))
                    or last in _LANGUAGE_CODES or last in _LANGUAGE_NAMES and last != "english" or last in SKIP_TAGS
                    or partial_track(p.stem, video.stem) or not p.is_file() or skip and skip(p) or _written_by_factrack(p)):
                continue
            found.append((not _is_english(last), p.name, p))
        return min(found)[-1] if found else None
    except OSError:
        return None


def _language(tags: list[str]) -> str | None:
    """en, eng, en-US, pt-BR or English: the first tag that names a language. Never sdh/cc/hi/forced."""
    for t in tags:
        t = t.lower()
        words = [w for w in re.split(r"[ _]", t) if w]
        named = next((_LANGUAGE_NAMES[w] for w in words if w in _LANGUAGE_NAMES), None)
        if named:
            return named
        if t not in _NOT_LANGUAGE and re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,4})?", t):
            return t
    return None


def viewer_subtitles(video: Path) -> list[dict]:
    """Subtitle files beside the video that a viewer can pick (every language, forced ones too), in a stable order:
    Movie.en.srt, Movie.en.forced.srt, Movie.eng.sdh.ass, and Subs/<episode>/2_English.srt or Subs/English.srt.
    Never Factrack's own trivia tracks (zxx, mis, or any file it wrote). Each: path, language, forced, sdh, format."""
    matches = _belongs_to(video)
    found: list[dict] = []
    for ext in VIEWER_EXTS:
        for p in video.parent.glob(f"{glob_escape(video.stem)}*.{_any_case(ext)}"):
            if len(p.name) <= len(video.stem) or p.name[len(video.stem)] != ".":
                continue
            tags = [t for t in p.name[len(video.stem):].split(".") if t and t.lower() != ext]
            found.append({"path": p, "tags": tags})
    seen = set()
    for sub in ("subs", "subtitles", "Subs", "Subtitles"):
        d = video.parent / sub
        for folder in (d / video.stem, d):
            if not folder.is_dir() or _identity(folder) in seen:
                continue
            seen.add(_identity(folder))
            for ext in VIEWER_EXTS:
                for p in folder.glob(f"*.{_any_case(ext)}"):
                    if not p.name.startswith("."):
                        found.append({"path": p, "tags": [t for t in p.stem.split(".") if t]})
    out = []
    for f in sorted(found, key=lambda f: str(f["path"])):
        lower = {t.lower() for t in f["tags"]}
        if not matches(f["path"]) or {"zxx", "mis", "factrack"} & lower or _written_by_factrack(f["path"]):
            continue
        # Downloaders also join flags with hyphens (en-forced, en.custom-hi). Preserve region
        # codes such as en-GB and es-419 when reading the language.
        words = [w for tag in f["tags"] for w in re.split(r"[-_ ()]+", tag.lower()) if w]
        tags = [re.sub(r"(?:[-_ ]+(?:forced|sdh|cc|hi))+$", "", t.lower()) for t in f["tags"]]
        language = _language(tags)
        if language is None and "hi" in tags:
            language = "hi"
            words.remove("hi")  # hi.hi has both the Hindi language and a hearing-impaired flag
        elif language and language.startswith("hi-"):
            words.remove("hi")
        out.append({"path": f["path"], "language": language, "forced": "forced" in words,
                    "sdh": bool({"sdh", "cc", "hi"}.intersection(words)), "format": f["path"].suffix.lower().lstrip(".")})
    return out


def text_charset(p: Path) -> str:
    """The character set a subtitle file is written in, for serving it unchanged: a byte-order mark's, UTF-8 when it
    reads as UTF-8, else Windows-1252 (what most subtitle tools on Windows write). Served as UTF-8 regardless, an
    accented line of a Windows-1252 or UTF-16 file came out garbled in any player that goes by the header."""
    with p.open("rb") as f:
        raw = f.read()
    if raw[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
        return "utf-32"
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16"
    head = raw[:4096]
    if len(raw) >= 4 and head.count(b"\x00") * 3 > len(head):  # UTF-16 or UTF-32 with no mark (as srt.read_srt)
        if head.count(b"\x00\x00\x00") * 6 > len(head):
            return "utf-32le" if raw[1:4] == b"\x00\x00\x00" else "utf-32be"
        return "utf-16le" if raw[1:2] == b"\x00" else "utf-16be"
    try:
        raw.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "windows-1252"


def _identity(p: Path):
    """What makes two paths one file or folder: on macOS and Windows "Subs" and "subs" name the same folder, and
    the names alone can't tell (resolve() keeps the case it was given). The device and inode can, where the file
    system has them; otherwise the case-folded full path."""
    try:
        st = p.stat()
        if st.st_ino:
            return (st.st_dev, st.st_ino)
    except OSError:
        pass
    try:
        return os.path.normcase(str(p.resolve())).casefold()
    except OSError:
        return str(p).casefold()


def _written_by_factrack(p: Path) -> bool:
    """Our own trivia/combined tracks must never be mistaken for the film's dialogue."""
    try:
        with p.open("rb") as f:
            return "\u24d8".encode() in f.read(65536)
    except OSError:
        return False


def glob_escape(s: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", s)


def dialogue_stream(disposition: dict, title: str, own: str = "") -> bool:
    """A subtitle track inside a video that can be its dialogue: not marked forced, commentary, lyrics or karaoke,
    and not titled as one of those or as signs and songs (partial_track; `own`: the video's file name)."""
    if any(disposition.get(k) for k in ("forced", "comment", "lyrics", "karaoke")):
        return False
    return not partial_track(title, own)


_probes: dict[tuple, dict] = {}  # what ffprobe said of the last files looked at
_probes_lock = threading.Lock()
_unprobed: set[str] = set()  # videos ffprobe couldn't read when last asked


def _probe(video: Path) -> dict:
    """The video's subtitle tracks, length and clock, asked for in one go and remembered while the file stays as it
    is: starting ffprobe is most of what a title costs, and one title asks three or four times. {} when it can't be read."""
    try:
        st = video.stat()
        key = (str(video), st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    except OSError:
        key = None
    with _probes_lock:
        if key in _probes:
            return _probes[key]
    try:  # a sleeping network drive can hang a read: give up rather than hold the queue forever
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_streams", "-show_format",
                              "-of", "json", str(video)], capture_output=True, text=True, timeout=120)
        report = json.loads(out.stdout) if out.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        report = {}
    if not isinstance(report, dict):
        report = {}
    with _probes_lock:
        _unprobed.discard(str(video)) if report else _unprobed.add(str(video))
    if key and report:
        with _probes_lock:
            while len(_probes) >= 64:
                _probes.pop(next(iter(_probes)))
            _probes[key] = report
    return report


def _format(video: Path) -> dict:
    found = _probe(video).get("format")
    return found if isinstance(found, dict) else {}


def _subtitle_streams(video: Path) -> list[dict]:
    if not shutil.which("ffprobe"):
        return []
    streams = _probe(video).get("streams")
    if not isinstance(streams, list):
        return []
    return [dict(s) for s in streams if isinstance(s, dict) and type(s.get("index")) is int and s["index"] >= 0
            and isinstance(s.get("codec_name"), str) and isinstance(s.get("tags") or {}, dict)
            and isinstance(s.get("disposition") or {}, dict)]


def embedded_text_streams(video: Path) -> list[dict]:
    streams = _subtitle_streams(video)
    usable = []
    for s in streams:
        if s.get("codec_name") not in TEXT_CODECS:
            continue
        tags = {k.lower(): str(v).lower() for k, v in (s.get("tags") or {}).items()}
        disp = s.get("disposition") or {}
        if not dialogue_stream(disp, tags.get("title", ""), video.stem):
            continue
        lang = tags.get("language", "und")
        s["_rank"] = 0 if _is_english(lang) else 1 if lang in ("und", "") else 2
        if s["_rank"] < 2:
            usable.append(s)
    return sorted(usable, key=lambda s: (s["_rank"], s["index"]))


IMAGE_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}
EXTRACT_TIMEOUT_S = 45 * 60  # a 70 GB remux read at a slow array's 50 MB/s takes about 25 minutes


_EDITION_TAG = re.compile(r"\{edition-([^}]+)\}", re.I)  # Plex and Jellyfin naming: "Movie (1982) {edition-Final Cut}.mkv"
# Plex's stacking names: "Movie - pt1", "Movie.cd2", "Movie [disc 1]", always set off from the name before it
_PART = re.compile(r"(?:[ ._-]+|(?<=[\])]))[\[(]?(?:cd|dvd|part|pt|disc|disk)[ ._-]?([0-9]{1,2})[\])]?$", re.I)


def edition_name(video: Path) -> str | None:
    """The cut a file says it is, from its name or its folder's ({edition-Director's Cut}), else None."""
    for name in (video.stem, video.parent.name):
        m = _EDITION_TAG.search(name)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _runs(videos: list[Path], known: list[list[Path]] = ()) -> tuple[list[list[Path]], list[Path]]:
    """(groups, later parts that can't be placed). Parts count from 1 with none missing: "Movie - cd1", "cd2" are one
    film; with cd2 missing, cd3 comes after a gap of unknown length, so it can't be placed. A set with no part 1
    ("DVD5" and "DVD9", or "Deathly Hallows Part 2" alone) is versions of the title, not parts. `known`: parts the
    media app itself stacked, in its order (Jellyfin and Emby name them in ways the names here may not)."""
    out, unplaced, taken = [], [], set()
    for stack in known:
        present = [p for p in stack if p in videos and p not in taken]
        if not present:
            continue
        run = []
        for p in stack:
            if p not in present:
                break
            run.append(p)
        if run:
            out.append(run)
        out.extend([p] for p in present if p not in run)
        unplaced += [p for p in present if p not in run]
        taken.update(present)
    groups: dict = {}
    for v in videos:
        if v in taken:
            continue
        m = _PART.search(v.stem)
        key = (str(v.parent), v.stem[:m.start()].lower(), v.suffix.lower()) if m and m.start() > 0 else (str(v),)
        groups.setdefault(key, []).append((int(m.group(1)) if m and m.start() > 0 else 0, v))
    for members in groups.values():
        members.sort(key=lambda x: x[0])
        numbers = [n for n, _ in members]
        if len(members) < 2 or numbers[0] != 1:
            out.extend([v] for _, v in members)
            continue
        k = 1
        while k < len(numbers) and numbers[k] == k + 1:
            k += 1
        out.append([v for _, v in members[:k]])
        for _, v in members[k:]:
            out.append([v])
            unplaced.append(v)
    return out, unplaced


def stacked(videos: list[Path], known: list[list[Path]] = ()) -> list[list[Path]]:
    """The videos of one title grouped into films: a film split into parts ("Movie - pt1.mkv", "Movie - pt2.mkv", also
    cd, part, disc, or as the media app stacked them) is one group in part order; every other file is a group of its
    own (another version, or a part after a missing one: see unplaced_parts)."""
    return _runs(videos, known)[0]


def unplaced_parts(videos: list[Path], known: list[list[Path]] = ()) -> set[Path]:
    """Later parts of a film whose earlier part is missing (cd1 and cd3 with no cd2): where they start in the film is
    unknown, so no note can be placed in them."""
    return set(_runs(videos, known)[1])


def video_duration_ms(video: Path) -> int | None:
    try:
        return int(float(_format(video)["duration"]) * 1000)
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def known_duration_ms(video: Path) -> int | None:
    """video_duration_ms(), only when this file has been read already: never starts ffprobe."""
    try:
        st = video.stat()
    except OSError:
        return None
    with _probes_lock:
        read = (str(video), st.st_size, st.st_mtime_ns, st.st_ctime_ns) in _probes
    return video_duration_ms(video) if read else None


def clock_start_ms(video: Path) -> int:
    """Where the file's clock starts. Players count from there: a disc's .m2ts often starts minutes in."""
    try:
        return round(float(_format(video)["start_time"]) * 1000)
    except (ValueError, KeyError, TypeError, OverflowError):
        return 0


def indexed_lines(video: Path, stream_index: int, text: bool = False) -> list[mkvindex.Line] | None:
    """A subtitle track's lines through the file's own index: seconds, where reading it all takes minutes. None when
    the file has no index that is sure to be whole."""
    if video.suffix.lower() not in (".mkv", ".mk3d"):
        return None
    tracks = [s["index"] for s in _subtitle_streams(video)]
    return mkvindex.lines(video, tracks.index(stream_index), len(tracks), text) if stream_index in tracks else None


def _from_index(video: Path, stream_index: int, dest: Path) -> bool:
    """The track written to `dest` as SubRip, as ffmpeg would, when the file's index can be used."""
    found = indexed_lines(video, stream_index, text=True)
    if not found or any(line.end_ms is None for line in found):
        return False
    zero, out = clock_start_ms(video), []
    for line in found:
        said = "\n".join(t for t in (line.text or "").splitlines() if t.strip())
        if said and line.end_ms > zero:
            out.append(f"{len(out) + 1}\n{format_time(max(0, line.start_ms - zero))} --> {format_time(line.end_ms - zero)}\n{said}\n")
    if not out:
        return False
    dest.write_text("\n".join(out), encoding="utf-8")
    return True


def extract_stream(video: Path, stream_index: int, dest: Path, progress=None,
                   timeout_s: int = EXTRACT_TIMEOUT_S) -> Path:
    """Copy one embedded text subtitle track out as SubRip: through the file's index, or else with ffmpeg. That has
    to read the whole file, so this reports how far it has got (progress(percent)) and gives up after timeout_s
    instead of hanging forever."""
    try:
        if _from_index(video, stream_index, dest):
            return dest
    except (OSError, subprocess.SubprocessError):
        pass  # (ffmpeg says what is wrong with the file)
    total = video_duration_ms(video) if progress else None
    cmd = ["ffmpeg", "-v", "error", "-nostats", "-progress", "pipe:1", "-y", "-i", str(video),
           "-map", f"0:{stream_index}", "-avoid_negative_ts", "disabled", "-f", "srt", str(dest)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    timed_out = []
    timer = threading.Timer(timeout_s, lambda: (timed_out.append(True), proc.kill()))
    timer.start()
    last = -5
    try:
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            if key == "out_time_us" and total and value.isdecimal():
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
    _from_zero(dest)
    return dest


def _from_zero(srt: Path) -> None:
    """Lines from before the picture starts, which ffmpeg writes with minus signs (00:00:-1,-224), start at zero.
    (Left to itself, ffmpeg moves every line of the film later instead, by as much as the first one is early.)"""
    text = srt.read_bytes()
    if b":-" in text or b",-" in text:
        time = rb"\d+:-?\d+:-?\d+,-?\d+"
        srt.write_bytes(re.sub(rb"(?m)^" + time + rb" --> " + time, lambda line: re.sub(
            time, lambda t: b"00:00:00,000" if b"-" in t[0] else t[0], line[0]), text))


@lru_cache(maxsize=512)
def _embedded_for_copy(video: Path, tag: str) -> tuple[tuple[int, str], ...]:
    """Keep only the ordered stream choices for this video identity. Never cache a failed or empty probe."""
    streams = embedded_text_streams(video)
    if not streams and str(video) in _unprobed:
        raise UnreadSubtitles(f"{video.name} couldn't be read, so Factrack can't tell if it has subtitles inside.")
    if not streams:
        raise NoSubtitles(
            f"No English text subtitles found for {video.name}. "
            "Add an .srt next to it."
        )
    return tuple((s["index"], (s.get("tags") or {}).get("language", "und")) for s in streams)


@contextmanager
def making(folder: Path):
    """A folder to make a cache file in, and how to keep what was made. When the settings disk is full or read-only the
    file is made in the system's temporary folder and not kept: a title was said to have no readable subtitles, and
    after three of the daily checks it was given up for good."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        spare = cannot_write(folder) is not None
    except OSError:
        spare = True
    with tempfile.TemporaryDirectory(prefix="factrack-", dir=None if spare else folder) as made:
        def keep(part: Path, dest: Path) -> None:
            if not spare:
                with suppress(OSError):  # (made again next time)
                    part.replace(dest)
        yield Path(made), keep


def find_subtitles(video: Path, workdir: Path | None = None, progress=None, skip=None) -> tuple[Path, str]:
    """Return (path to an .srt with the dialogue, description of where it came from). `progress(message)` hears
    about slow steps, such as reading a subtitle track out of a large video file."""
    path, where, _ = find_dialogue(video, workdir, progress, skip)
    return path, where


def find_dialogue(video: Path, workdir: Path | None = None, progress=None, skip=None) -> tuple[Path, str, list[Cue]]:
    """Return the cues we validated, without opening a cache file a second time after it could change."""
    from .srt import read_srt
    side = sidecar_candidates(video, skip=skip)
    workdir = workdir or Path(tempfile.mkdtemp(prefix="factrack-"))
    # A replacement video may keep its old pathname and have an earlier modification time.
    def identity(path: Path) -> str:
        try:
            st = path.stat()
            key = (str(path.absolute()), st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        except OSError:
            key = (str(path.absolute()),)
        return hashlib.sha256(repr(key).encode()).hexdigest()[:24]

    tag, unread = identity(video), None
    for candidate in side:
        try:
            cues = read_srt(candidate)
            if cues:
                path, where, moved = match_to_video(candidate, video, workdir, tag, progress)
                if path != candidate:
                    cues = moved
                if cues:
                    return path, where, cues
        except OSError as e:
            if not isinstance(e, FileNotFoundError):  # (deleted since the folder was read: gone, not unread)
                unread = UnreadSubtitles(f"The subtitle file {candidate.name} couldn't be read: {e.strerror or e}.")
            continue

    def cached(dest: Path, source: Path, make) -> tuple[Path, list[Cue]]:
        try:  # reuse a readable conversion of this exact file
            cues = read_srt(dest) if dest.is_file() and dest.stat().st_mtime >= source.stat().st_mtime else []
        except OSError:
            cues = []
        if cues:
            try:  # used again: the cache clean-up (Store.prune_cache) goes by when a file was last used
                os.utime(dest)
            except OSError:
                pass
        else:
            try:
                # Concurrent title previews and publishing must never share a partial file.
                with making(workdir) as (folder, keep):
                    part = folder / "dialogue.srt"
                    make(part)
                    cues = read_srt(part)
                    if not cues:
                        raise NoSubtitles(f"No dialogue in {source.name}")
                    keep(part, dest)
            except subprocess.TimeoutExpired as e:
                raise NoSubtitles(f"Reading the subtitles inside {source.name} took over {e.timeout // 60} minutes, so "
                                  "Factrack stopped. Put an .srt next to the video, or let Plex download one.") from e
            except (subprocess.CalledProcessError, OSError) as e:  # unreadable file: try the next option
                why = getattr(e, "strerror", None) or "FFmpeg stopped with an error"
                raise UnreadSubtitles(f"The subtitles of {source.name} couldn't be read: {why}.") from e
        return dest, cues

    if shutil.which("ffmpeg"):  # other sidecar formats Plex supports: convert them
        for ext in ("ass", "ssa", "vtt"):
            for other in sidecar_candidates(video, ext, skip=skip):
                try:
                    dest, cues = cached(
                        workdir / f"converted-{identity(other)}.srt", other,
                        lambda d, src=other: subprocess.run(
                            ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-f", "srt", str(d)],
                            check=True, timeout=300))
                    return dest, f"the subtitle file {other.name}", cues
                except NoSubtitles:
                    continue
    try:
        streams = _embedded_for_copy(video, tag)
    except NoSubtitles:
        if unread:
            raise unread from None
        raise
    try:
        gb = video.stat().st_size / 1e9
    except OSError:
        gb = 0
    size = f" ({gb:.0f} GB)" if gb >= 1 else ""
    say = progress or (lambda m: None)
    for i, (index, lang) in enumerate(streams):
        def extract(dest, stream=index):
            say(f"Reading the subtitles inside the video file{size}. Large files take a few minutes, only the first time")
            extract_stream(video, stream, dest, lambda pct: say(
                f"Reading the subtitles inside the video file{size}: {pct}%"))

        try:
            dest, cues = cached(workdir / f"{tag}.{index}.extracted.srt", video, extract)
        except NoSubtitles:
            if i == len(streams) - 1:
                raise
            continue
        return dest, f"the subtitles inside the video (track {index}, {lang})", cues


# A subtitle file someone put next to a video is often from another release of the same title (a TV broadcast
# instead of the Blu-ray, say): same words, different times. Notes timed on it then land at the wrong moment while
# Factrack says they fit. The video's own subtitles show when each line really appears, even when they are images
# Factrack can't read, so the file's times are checked against them and moved to match.
MATCH_WINDOW_MS = 300        # a file line and a video line this close together are the same line
MATCH_SEARCH_MS = 5 * 60_000  # the largest difference looked for (a cold open or a recap left out)
MATCH_MIN_SHARE = 0.15       # at least this share of the file's lines must meet a video line ...
MATCH_OVER_CHANCE = 2.0      # ... and at least this many times as many as would by chance
MATCH_STANDS_OUT = 8.0      # and the difference they agree on must stand this far above the others
MATCH_SEGMENT_MS = 3 * 60_000  # the difference may change slowly: it is measured again every few minutes
MATCH_DRIFT_MS = 4_000      # how far from the straight line it may wander
MATCH_IGNORE_MS = 400        # closer than this everywhere: leave the file as it is
_SOUNDS = re.compile(r"\[[^\]]*\]|\([^)]*\)|[♪#*]|^[A-Z][A-Z .'-]*:")


def spoken(text: str) -> bool:
    """False for lines that are only a sound or music ("[Gunshot echoes]", "♪ ♪"): a disc's own subtitles
    usually leave those out, so they can't be matched."""
    return bool(re.search(r"[A-Za-z0-9]", _SOUNDS.sub("", text)))


def reference_stream(video: Path) -> dict | None:
    """The video's own English (or untagged) subtitle track, text or image, for its timing only."""
    streams = _subtitle_streams(video)
    usable = []
    for s in streams:
        if s.get("codec_name") not in TEXT_CODECS | IMAGE_CODECS:
            continue
        tags = {k.lower(): str(v).lower() for k, v in (s.get("tags") or {}).items()}
        if not dialogue_stream(s.get("disposition") or {}, tags.get("title", ""), video.stem):
            continue
        lang = tags.get("language", "und")
        rank = 0 if _is_english(lang) else 1 if lang in ("und", "") else 2
        if rank < 2:
            usable.append((rank, s["index"], s))
    return min(usable, key=lambda t: t[:2])[2] if usable else None


def stream_start_times(video: Path, index: int, image: bool = True, timeout_s: int = EXTRACT_TIMEOUT_S) -> list[int]:
    """When each line of one subtitle track appears (ms). Image subtitles also have an empty "clear" packet per
    line; those are left out by size where the size is known, and the matching below tolerates the rest."""
    if (found := indexed_lines(video, index)) is not None:
        return [line.start_ms for line in found if not image or line.size > 64]
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", str(index), "-show_entries",
                          "packet=pts_time,size", "-of", "csv=p=0", str(video)],
                         capture_output=True, text=True, timeout=timeout_s, check=True)
    times = []
    for line in out.stdout.splitlines():
        parts = line.strip().split(",")
        try:
            ms = round(float(parts[0]) * 1000)
        except (ValueError, IndexError, OverflowError):
            continue
        size = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdecimal() else None
        if not image or size is None or size > 64:  # a PGS "clear the screen" packet is a few dozen bytes
            times.append(ms)
    return sorted(times)


def fit_times(file_ms: list[int], video_ms: list[int]) -> dict | None:
    """How to move the file's times to the video's: {"points": [[t, difference], ...], "share": ...}, so that a
    line at t belongs at t plus the difference there (straight lines between the points). None when they can't
    be lined up. The file and the video's subtitles don't have to split lines the same way: one shared line
    start in five is plenty to tell the true difference from chance."""
    import bisect
    from collections import Counter
    from statistics import median
    file_ms, video_ms = sorted(file_ms), sorted(video_ms)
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
    best = max(bins, key=lambda k: bins[k] + bins[k - 1] + bins[k + 1])
    shift, rate = best * 200 + 100.0, 1.0

    def nearest(want: float) -> int:
        i = bisect.bisect_left(video_ms, want)
        return min((video_ms[j] for j in (i - 1, i) if 0 <= j < len(video_ms)), key=lambda v: abs(v - want))

    def pairs(at, window: int) -> list[tuple[int, int]]:
        got = []
        for c in file_ms:
            r = nearest(at(c))
            if abs(r - at(c)) <= window:
                got.append((c, r))
        return got

    for window in (2000, 1000):  # a straight line through the matches, tighter each time
        got = pairs(lambda c: shift + rate * c, window)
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
    # Then the difference every few minutes, from the lines that met within a second and a half of that line, so a
    # difference that drifts or jumps (a scene cut from one release) is followed.
    points = []  # what's left over after the straight line, every few minutes: the most common leftover there
    for start in range(0, int(file_ms[-1]) + 1, MATCH_SEGMENT_MS):
        left = []
        for c in file_ms:
            if start <= c < start + MATCH_SEGMENT_MS:
                want = shift + rate * c
                lo = bisect.bisect_left(video_ms, want - MATCH_DRIFT_MS)
                hi = bisect.bisect_right(video_ms, want + MATCH_DRIFT_MS)
                left += [r - want for r in video_ms[lo:hi]]
        if not left:
            continue
        near: Counter = Counter(int(x // 100) for x in left)
        top = max(near, key=lambda k: sum(near[k + j] for j in range(-2, 3)))
        close = [x for x in left if abs(x - (top * 100 + 50)) <= 300]
        if len(close) >= 5:
            points.append([start + MATCH_SEGMENT_MS // 2, round(median(close))])
    fit = {"shift": round(shift, 1), "rate": rate, "points": points or [[0, 0]]}
    matched = len(pairs(lambda c: c + moved_by(fit, c), MATCH_WINDOW_MS)) / len(file_ms)
    span = max(1, video_ms[-1] - video_ms[0])
    chance = min(1.0, 2 * MATCH_WINDOW_MS * len(video_ms) / span)  # share a random line would meet anyway
    # How far the straight line's matches stand above chance, in steps of chance's usual spread: unrelated files
    # reach about 4, a real pair far more.
    expected = len(file_ms) * chance
    on_line = len(pairs(lambda c: shift + rate * c, MATCH_WINDOW_MS))
    stands_out = (on_line - expected) / max(1.0, expected * (1 - chance)) ** 0.5
    if matched < max(MATCH_MIN_SHARE, MATCH_OVER_CHANCE * chance) or stands_out < MATCH_STANDS_OUT:
        return None
    fit.update(share=round(matched, 3), chance=round(chance, 3), stands_out=round(stands_out, 1))
    return fit


def moved_by(fit: dict, t: float) -> float:
    """The difference to add to a file time t: the straight line, plus what's left over measured every few
    minutes (straight lines between those points, flat past the ends)."""
    pts = fit["points"]
    line = fit["shift"] + (fit["rate"] - 1) * t
    if t <= pts[0][0]:
        return line + pts[0][1]
    for (t0, d0), (t1, d1) in zip(pts, pts[1:]):
        if t <= t1:
            return line + d0 + (d1 - d0) * (t - t0) / (t1 - t0)
    return line + pts[-1][1]


def _valid_fit(fit) -> bool:
    """An explicit null records a completed check with no match. A broken fit needs recalculating."""
    if fit is None:
        return True
    if not isinstance(fit, dict):
        return False
    rate, shift, pts = fit.get("rate"), fit.get("shift"), fit.get("points")
    if not (type(rate) in (int, float) and 0.9 < rate < 1.1 and type(shift) in (int, float)
            and abs(shift) < 2**53 and isinstance(pts, list) and pts):
        return False
    last = -1
    for point in pts:
        if not (isinstance(point, list) and len(point) == 2 and type(point[0]) is int
                and last < point[0] < 2**53 and type(point[1]) is int and abs(point[1]) <= MATCH_DRIFT_MS):
            return False
        last = point[0]
    return True


def match_to_video(sub: Path, video: Path, workdir: Path, tag: str, progress=None) -> tuple[Path, str, list[Cue]]:
    """The subtitle file next to a video, its times moved to match the video's own subtitles when they differ. With the
    moved lines, or none when they stay as they are."""
    from .srt import parse_srt, read_srt
    plain = (sub, f"the subtitle file {sub.name}", [])
    try:
        mtime = int(video.stat().st_mtime)
        stamp = f"7-{hashlib.sha1(sub.read_bytes()).hexdigest()}-{mtime}"  # 7: italics kept
    except OSError:
        return plain
    note = workdir / f"{tag}.timing.json"
    try:
        saved = json.loads(note.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    # The tag identifies this exact video. Reuse its cue starts even if the sidecar changed.
    # A failed probe must not silently undo a previously verified timing correction.
    video_ms = saved.get("video_ms")
    usable = (saved.get("video") == mtime and isinstance(video_ms, list) and bool(video_ms)
              and all(type(t) is int and abs(t) < 2**53 for t in video_ms))
    if not (usable and saved.get("stamp") == stamp and saved.get("checked") is True
            and "fit" in saved and _valid_fit(saved["fit"])):
        if not usable:
            ref = reference_stream(video)
            if ref is None:
                return plain
            say = progress or (lambda m: None)
            say("Checking that the subtitle file's times match the video (only the first time; large files take "
                "a few minutes)")
            try:
                video_ms = stream_start_times(video, ref["index"], ref.get("codec_name") in IMAGE_CODECS)
            except (OSError, subprocess.SubprocessError):
                return plain
        cues = read_srt(sub)
        fit = fit_times([c.start_ms for c in cues if spoken(c.text)], video_ms)
        saved = {"stamp": stamp, "fit": fit, "checked": bool(video_ms), "video": mtime,
                 "video_ms": video_ms}
        try:
            with making(workdir) as (folder, keep):
                partial = folder / "timing.json"
                partial.write_text(json.dumps(saved), encoding="utf-8")
                keep(partial, note)
        except OSError:
            pass
    if not saved.get("checked"):
        return plain
    fit = saved.get("fit")
    if not fit:
        return sub, (f"the subtitle file {sub.name}. Its times don't match the video's own subtitles, so facts "
                     "may come at the wrong moment. A subtitle file made for this release fixes that"), []
    cues = read_srt(sub)
    diffs = [moved_by(fit, t) for t in [0] + [t for t, _ in fit["points"]] + [cues[-1].start_ms if cues else 0]]
    if all(abs(d) < MATCH_IGNORE_MS for d in diffs):
        return plain
    dest = workdir / f"{tag}.{stamp}.matched.srt"
    blocks = []
    for c in cues:
        d = moved_by(fit, c.start_ms)
        if c.end_ms + d > 0:
            blocks.append(f"{len(blocks) + 1}\n{format_time(c.start_ms + d)} --> {format_time(c.end_ms + d)}\n"
                          + "\n".join(c.styled or c.lines or (c.text,)) + "\n")  # italics kept
    text = "\n".join(blocks)
    try:
        with making(workdir) as (folder, keep):
            part = folder / "matched.srt"
            part.write_text(text, encoding="utf-8")
            keep(part, dest)
    except OSError:
        pass  # made again next time
    a, b = diffs[0], diffs[-1]
    lo, hi = sorted((abs(a), abs(b)))
    later = a + b > 0
    how = (f"{abs(a + b) / 2000:.1f} s" if hi - lo < 1000 else f"{abs(a) / 1000:.0f} to {abs(b) / 1000:.0f} s")
    return dest, f"the subtitle file {sub.name}, moved {how} {'later' if later else 'earlier'} to match the video", parse_srt(text)
