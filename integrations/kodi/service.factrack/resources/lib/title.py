"""Which title is playing, and its facts. Kodi's own modules stay out of this file so it can be tested without Kodi."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from http.client import HTTPException
from itertools import chain
from urllib.parse import urlsplit

from . import factrack_client as fk

# Only inspect tags after the video's own name (e.g. Signs.en.srt).
NON_DIALOGUE = {"zxx", "mis", "factrack", "forced", "foreign", "commentary", "commentaries", "trivia"}
PARTIAL = {"signs", "sign", "songs", "song", "lyrics", "karaoke"}
ENGLISH = re.compile(r"(^|[._ -])(en|eng|english)([._ -]|$)", re.I)
# Match the server's bonus-file conventions when guessing from local filenames.
EXTRA = re.compile(r"(?:-(?:behindthescenes|deleted|deletedscene|featurette|interview|scene|short|other|clip|extra)"
                   r"|(?:^|[ ._-])(?:trailer|sample))[0-9]*$", re.I)
MAX_SUBTITLES = 5_000_000


def imdb_id(value) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"tt\d{7,9}", value) else None


def provider_id(ids, default="", series=False):
    """Use an explicit Kodi namespace. A bare numeric default can belong to any scraper."""
    ids = ids if isinstance(ids, dict) else {}
    imdb = imdb_id(ids.get("imdb")) or imdb_id(default)
    if imdb:
        return imdb
    for kind in (("tmdb", "tvdb") if series else ("tmdb",)):
        value = ids.get(kind)
        if type(value) in (str, int) and re.fullmatch("[1-9][0-9]{0,11}", str(value)):
            return f"{kind}-{value}"
    return ""


def server_title(info):
    """Fallback for a configured server after all ordinary IMDb matches have failed."""
    kind, movie, show, season, episode = info
    if kind == "movie" and isinstance(movie, str) and re.fullmatch(r"tmdb-[1-9][0-9]{0,11}", movie):
        return {"imdb": movie, "season": None, "episode": None}
    if (kind == "episode" and isinstance(show, str) and re.fullmatch(r"(?:tmdb|tvdb)-[1-9][0-9]{0,11}", show)
            and all(type(x) is int and x >= 0 for x in (season, episode))):
        return {"imdb": show, "season": season, "episode": episode}
    return None


def which(path: str, kind: str = "", imdb: str = "", show_imdb: str = "", season: int = -1, episode: int = -1,
          nfo: str | None = None, show_nfo: str | None = None) -> dict | None:
    """{"imdb", "season", "episode"} for what Kodi says is playing. Kodi's library knows best; a file that isn't in
    the library is told by its name and .nfo (SPEC Appendix D), as a Factrack server does it."""
    tagged_episode = kind == "episode" and all(type(x) is int and x >= 0 for x in (season, episode))
    if tagged_episode and imdb_id(show_imdb):
        return {"imdb": show_imdb, "season": season, "episode": episode}
    if kind == "movie" and imdb_id(imdb):
        return {"imdb": imdb, "season": None, "episode": None}
    if not local_file(path):
        # Never infer a movie from the query parameters of a stream, or send an
        # episode's own ID as a film. Some providers only supply the movie ID.
        if not kind and imdb_id(imdb) and (episode is None or episode < 0):
            return {"imdb": imdb, "season": None, "episode": None}
        return None
    # A trailer beside the main feature can inherit the same folder ID.
    filename = path.replace("\\", "/").rsplit("/", 1)[-1]
    if EXTRA.search(filename.rsplit(".", 1)[0]):
        return None
    found = fk.identify(path, nfo, show_nfo)
    if kind == "movie" and found.get("kind") != "movie":
        return None
    if kind == "episode":
        # A named file can lack SxxExx entirely. In that case consult only
        # the show folder and tvshow.nfo for IDs, never the episode's own ID.
        if found["kind"] != "episode":
            if not tagged_episode:
                return None
            found = fk.identify(path, "<episodedetails/>", show_nfo)
        series = imdb_id(show_imdb) or imdb_id(found["ids"].get("imdb"))
        if not tagged_episode:
            season, episode = found["season"], found["episode"]
        if series and season is not None and episode is not None:
            return {"imdb": series, "season": season, "episode": episode}
        return None
    if not kind and imdb_id(imdb) and found.get("kind") == "movie" and (episode is None or episode < 0):
        return {"imdb": imdb, "season": None, "episode": None}
    ids = found.get("ids") or {}
    if not found.get("key") or not imdb_id(ids.get("imdb")):
        return None  # (the community files titles by IMDb id; a name alone could be the wrong film)
    if found["kind"] == "episode":
        if found.get("season") is None or found.get("episode") is None:
            return None
        return {"imdb": ids["imdb"], "season": found["season"], "episode": found["episode"]}
    return {"imdb": ids["imdb"], "season": None, "episode": None}


def local_file(path):
    """Only try companion files on ordinary local paths and browsable file shares."""
    return bool(path) and ("://" not in path or path.lower().startswith(("smb://", "nfs://", "file://")))


def server_address(value):
    address = (value or "").strip()
    if not address:
        return ""
    if "://" not in address:
        address = "http://" + address
    try:
        parts = urlsplit(address)
        if (parts.scheme in ("http", "https") and parts.hostname and parts.username is None and not parts.netloc.endswith(":")
                and not parts.query and not parts.fragment and parts.port != 0
                and not any(ch.isspace() for ch in address)):
            return address.rstrip("/")
    except ValueError:
        pass
    raise ValueError("Check the Factrack server address")


def decode_sidecar(raw: bytes) -> str:
    """Read local NFO and dialogue files without assuming all editors write UTF-8."""
    if raw.startswith((b"\xff\xfe\0\0", b"\0\0\xfe\xff")):
        return raw.decode("utf-32", "replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    sample = raw[:4096]
    if b"\0" in sample:
        # Even translated SRT and VTT files have an ASCII time separator.
        for enc, width in (("utf-32-le", 4), ("utf-32-be", 4), ("utf-16-le", 2), ("utf-16-be", 2)):
            offset = sample.find("-->".encode(enc))
            if (offset >= 0 and offset % width == 0) or sample.startswith("<".encode(enc)):
                return raw.decode(enc, "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def dialogue_files(video_name: str, names: list[str]) -> list[str]:
    """Rank eligible dialogue files for this copy. Prefer English and retain the exact on-disk spelling."""
    def normalized(name):
        return unicodedata.normalize("NFC", name).casefold()

    stem = normalized(re.sub(r"\.[^.]+$", "", video_name))
    videos, subtitles = set(), []
    for name in names:
        filename = normalized(name)
        if not filename.startswith(stem + "."):
            continue
        base, _, extension = filename.rpartition(".")
        if extension in fk.VIDEO_EXTENSIONS:
            videos.add(base)
        elif extension in ("srt", "vtt"):
            subtitles.append((base, filename, name))

    candidates = []
    for base, filename, original in subtitles:
        # Alien.3.en.srt belongs to Alien.3.mkv when both videos share a folder.
        while len(base) > len(stem) and base not in videos:
            base = base.rpartition(".")[0]
        if base != stem:
            continue
        suffix = filename[len(stem):].replace("_", ".")
        tags = set(re.split("[^a-z]+", suffix))
        if tags & NON_DIALOGUE or (tags & PARTIAL and not tags & {"full", "dialogue", "dialog"}):
            continue
        candidates.append((not ENGLISH.search(suffix), len(original), original))
    return [name for _, _, name in sorted(candidates)]


def dialogue_file(video_name: str, names: list[str]) -> str | None:
    return next(iter(dialogue_files(video_name, names)), None)


def dialogue_cues(text):
    cues = fk.fitting_cues(fk.parse_srt(text)) if text else []
    # A renamed Factrack or combined track can look like an ordinary English file.
    if any(line.startswith("ⓘ") for cue in cues for line in cue["lines"]):
        return []
    return cues


def server_track(server, key, level, spoilers, timeout=20):
    # An omitted flag inherits the server's setting. Kodi has its own switch,
    # so send the explicit choice for both the timeline and playback.
    if level not in ("light", "medium", "heavy"):
        level = "medium"
    url = (server + "/api/v1/tracks/" + key +
           "?source=both&set=official&lang=en&level=" + level + "&spoilers=" + str(spoilers).lower())
    return fk._get_json(url, timeout=timeout)


def facts(title: dict, level: str = "medium", spoilers: bool = False, server: str = "",
          subtitles: str | list[dict] | None = None, duration_ms: int | None = None,
          *, alternatives: Iterable[list[dict]] = (),
          current: Callable[[], bool] = lambda: True) -> tuple[list[dict], bool]:
    """The facts to show, and whether they are timed to this copy's own dialogue. With a server its facts are added to
    the community's; when it doesn't answer, the community's still come."""
    cues = subtitles if isinstance(subtitles, list) else dialogue_cues(subtitles)
    fitted = False
    track = None
    if server:
        key = fk.title_path(title["imdb"], title["season"], title["episode"])
        try:
            track = server_track(server, key, level, spoilers)
        except (OSError, ValueError, HTTPException):
            pass  # Preserve the existing community fallback for unavailable servers.
    if not isinstance(track, dict) or not isinstance(track.get("notes"), list):
        # A timeout can outlive the movie. Don't start a fresh community
        # request after playback ends or for a server-only identifier.
        if not current() or not imdb_id(title["imdb"]):
            return [], False
        track = fk.fetch_track(title["imdb"], title["season"], title["episode"], level=level, spoilers=spoilers,
                               source="community", duration_ms=None if cues else duration_ms)
    elif duration_ms and not cues:
        track = fk.to_cut(track, None, duration_ms)[0]
    if not current():
        return [], False
    if cues and isinstance(track, dict) and isinstance(track.get("notes"), list):
        # Sync each candidate against the original track. A parsed subtitle can
        # be unrelated, and a runtime match alone says nothing about dialogue.
        original = track
        partial = None
        for candidate in chain((cues,), alternatives):
            track, report = fk.sync(original, candidate, duration_ms=duration_ms)
            if report.get("timing_matches") and partial is None:
                fitted = True
                break
            if report.get("anchored"):
                # Two films can share dialogue, especially remakes. If a match
                # hides at least half the cards, keep it as a possible shorter
                # cut, but let a clear majority of matching lines beat it.
                kept = len(track["notes"])
                hidden = len(report["hidden"])
                if kept > hidden and (partial is None or 2 * report["anchored"] > kept + hidden):
                    fitted = True
                    break
                if partial is None:
                    partial = track
            if not any(fk.usable(n) and n.get("anchor") for n in original["notes"]):
                break
        if not fitted and partial is not None:
            track, fitted = partial, True
    raw = track.get("notes") if isinstance(track, dict) else None
    notes = [n for n in raw or [] if fk.usable(n) and n["text"].strip()
             and (spoilers or n.get("spoiler") is not True)]
    return sorted(notes, key=lambda n: n["start_ms"]), fitted


def showing(notes: list[dict], at_ms: int) -> dict | None:
    on = [n for n in notes if n["start_ms"] <= at_ms < n["start_ms"] + n["duration_ms"]]
    return max(on, key=lambda n: n["start_ms"]) if on else None


def words(note: dict, unchecked_label: str) -> str:
    # Kodi interprets bracketed formatting tags in labels. Show the note literally.
    text = safe_text(note.get("text"))
    return f"({unchecked_label})  {text}" if fk.unchecked(note) else text


def safe_text(text):
    cleaned = fk.no_controls(fk.clean(text)) if isinstance(text, str) else ""
    return fk.plain(cleaned).replace("[", "［").replace("]", "］")


def credit(note):
    sources = note.get("sources")
    for source in sources if isinstance(sources, list) else ():
        if isinstance(source, dict):
            name = safe_text(source.get("name"))
            if name:
                return name if len(name) <= 38 else name[:37].rstrip() + "…"
    return ""


def full_note(note, text):
    """Keep credits compact on the video, but show all supplied sources in the reader."""
    parts = [text]
    if fk.unchecked(note):
        parts.append(fk.UNCHECKED_WARNING)
    sources = note.get("sources")
    # Different supporting quotes may point to the very same publication.
    # The reader lists references in first-cited order, once per name and URL.
    references = {}
    for source in sources if isinstance(sources, list) else ():
        if not isinstance(source, dict):
            continue
        name = safe_text(source.get("name"))
        url = source.get("url")
        lines = [name] if name else []
        # The Kodi text viewer displays the reference as text. Never open it.
        if isinstance(url, str) and not any(ch.isspace() for ch in url):
            try:
                parsed = urlsplit(url)
                if parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None:
                    lines.append(safe_text(url))
            except ValueError:
                pass
        if lines:
            references["\n".join(lines)] = None
    if references:
        parts.append(("Source" if len(references) == 1 else "Sources") + "\n" + "\n\n".join(references))
    return "\n\n".join(parts)


def reader_text(text):
    """Kodi's text viewer clips long addresses instead of wrapping at URL punctuation."""
    def wrap_address(match):
        url = match.group()
        lines = []
        start = 0
        while len(url) - start > 56:
            end = start + 56
            boundary = max(url.rfind(mark, start + 34, end) for mark in "/?&=#-_")
            if boundary >= 0:
                end = boundary + 1
            else:
                # Keep a percent-encoded byte together even in a long ID.
                escape = url.find("%", end - 2, end)
                if escape >= 0:
                    end = escape
            lines.append(url[start:end])
            start = end
        lines.append(url[start:])
        return "\n".join(lines)

    return re.sub(r"^https?://\S+$", wrap_address, text, flags=re.I | re.M)


def card_lines(text, width=51, limit=7):
    # Measure wide characters too. Keep very long unbroken tokens inside the card.
    lines = []
    for line in fk.wrap(text, width):
        while fk.columns(line) > width and len(lines) < limit:
            end = width
            while end > 1 and fk.columns(line[:end]) > width:
                end -= 1
            lines.append(line[:end])
            line = line[end:]
        if line:
            lines.append(line)
        if len(lines) > limit:
            lines[limit - 1] = lines[limit - 1][:-1].rstrip() + "…"
            break
    return lines[:limit]
