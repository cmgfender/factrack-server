"""Which title is playing, and its facts. Kodi's own modules stay out of this file so it can be tested without Kodi."""
from __future__ import annotations

import re
from http.client import HTTPException
from urllib.parse import urlsplit

from . import factrack_client as fk

SUBTITLE_NAMES = re.compile(r"\.(srt|vtt)$", re.I)
OURS = re.compile(r"\.(zxx|mis)(\.|$)|\bfactrack\b", re.I)  # a Factrack server's own tracks: facts, not dialogue
ENGLISH = re.compile(r"(^|[._ -])(en|eng|english)([._ -]|$)", re.I)
MAX_SUBTITLES = 5_000_000


def imdb_id(value) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"tt\d{7,9}", value) else None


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


def dialogue_file(video_name: str, names: list[str]) -> str | None:
    """The subtitle file beside the video to time the facts by: English before any other, never one of Factrack's."""
    stem = re.sub(r"\.[^.]+$", "", video_name).casefold()
    # (the dot matters: "Alien 3.en.srt" in the same folder is another film's, and timed Alien's facts to it)
    mine = [n for n in names if SUBTITLE_NAMES.search(n) and n.casefold().startswith(stem + ".") and not OURS.search(n[len(stem):])
            and not re.search(r"\b(?:forced|commentary|signs?)\b", n[len(stem):].replace("_", "."), re.I)]
    if not mine:
        return None
    return min(mine, key=lambda n: (not ENGLISH.search(n[len(stem):]), len(n), n))


def server_track(server, key, level, spoilers, timeout=20):
    # An omitted flag inherits the server's setting. Kodi has its own switch,
    # so send the explicit choice for both the timeline and playback.
    if level not in ("light", "medium", "heavy"):
        level = "medium"
    url = (server + "/api/v1/tracks/" + key +
           "?source=both&set=official&lang=en&level=" + level + "&spoilers=" + str(spoilers).lower())
    return fk._get_json(url, timeout=timeout)


def facts(title: dict, level: str = "medium", spoilers: bool = False, server: str = "", subtitles: str | None = None,
          duration_ms: int | None = None) -> tuple[list[dict], bool]:
    """The facts to show, and whether they are timed to this copy's own dialogue. With a server its facts are added to
    the community's; when it doesn't answer, the community's still come."""
    cues = fk.fitting_cues(fk.parse_srt(subtitles)) if subtitles else []
    track = None
    if server:
        key = fk.title_path(title["imdb"], title["season"], title["episode"])
        try:
            track = server_track(server, key, level, spoilers)
        except (OSError, ValueError, HTTPException):
            pass  # Preserve the existing community fallback for unavailable servers.
    if not isinstance(track, dict) or not isinstance(track.get("notes"), list):
        track = fk.fetch_track(title["imdb"], title["season"], title["episode"], level=level, spoilers=spoilers,
                               source="community", cues=cues or None, duration_ms=duration_ms)
    elif cues:
        # If the dialogue does not match, sync can still identify a known cut.
        track = fk.sync(track, cues, duration_ms=duration_ms)[0]
    elif duration_ms:
        track = fk.to_cut(track, None, duration_ms)[0]
    raw = track.get("notes") if isinstance(track, dict) else None
    notes = [n for n in raw or [] if fk.usable(n) and n["text"].strip()
             and (spoilers or n.get("spoiler") is not True)]
    return sorted(notes, key=lambda n: n["start_ms"]), bool(cues)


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
