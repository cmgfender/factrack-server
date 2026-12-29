"""Which title is playing, and its facts. Kodi's own modules stay out of this file so it can be tested without Kodi."""
from __future__ import annotations

import re

from . import factrack_client as fk

SUBTITLE_NAMES = re.compile(r"\.(srt|vtt)$", re.I)
OURS = re.compile(r"\.(zxx|mis)(\.|$)|\bfactrack\b", re.I)  # a Factrack server's own tracks: facts, not dialogue
ENGLISH = re.compile(r"(^|[._ -])(en|eng|english)([._ -]|$)", re.I)
MAX_SUBTITLES = 5_000_000


def _imdb(value) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"tt\d{7,9}", value) else None


def which(path: str, kind: str = "", imdb: str = "", show_imdb: str = "", season: int = -1, episode: int = -1,
          nfo: str | None = None, show_nfo: str | None = None) -> dict | None:
    """{"imdb", "season", "episode"} for what Kodi says is playing. Kodi's library knows best; a file that isn't in
    the library is told by its name and .nfo (SPEC Appendix D), as a Factrack server does it."""
    if kind == "episode" and _imdb(show_imdb) and season >= 0 and episode > 0:
        return {"imdb": show_imdb, "season": season, "episode": episode}
    if kind in ("movie", "") and _imdb(imdb) and kind == "movie":
        return {"imdb": imdb, "season": None, "episode": None}
    found = fk.identify(path, nfo, show_nfo)
    ids = found.get("ids") or {}
    if not found.get("key") or not _imdb(ids.get("imdb")):
        return None  # (the community files titles by IMDb id; a name alone could be the wrong film)
    if found["kind"] == "episode":
        if found.get("season") is None or found.get("episode") is None:
            return None
        return {"imdb": ids["imdb"], "season": found["season"], "episode": found["episode"]}
    return {"imdb": ids["imdb"], "season": None, "episode": None}


def dialogue_file(video_name: str, names: list[str]) -> str | None:
    """The subtitle file beside the video to time the facts by: English before any other, never one of Factrack's."""
    stem = re.sub(r"\.[^.]+$", "", video_name).casefold()
    # (the dot matters: "Alien 3.en.srt" in the same folder is another film's, and timed Alien's facts to it)
    mine = [n for n in names if SUBTITLE_NAMES.search(n) and n.casefold().startswith(stem + ".") and not OURS.search(n[len(stem):])]
    if not mine:
        return None
    return min(mine, key=lambda n: (not ENGLISH.search(n[len(stem):]), "forced" in n.casefold(), len(n), n))


def facts(title: dict, level: str = "medium", spoilers: bool = False, server: str = "", subtitles: str | None = None,
          duration_ms: int | None = None) -> tuple[list[dict], bool]:
    """The facts to show, and whether they are timed to this copy's own dialogue. With a server its facts are added to
    the community's; when it doesn't answer, the community's still come."""
    cues = fk.fitting_cues(fk.parse_srt(subtitles)) if subtitles else []
    track = fk.fetch_track(title["imdb"], title["season"], title["episode"], level=level, spoilers=spoilers,
                           source="both" if server else "community", server=server or None,
                           cues=cues or None, duration_ms=None if cues else duration_ms)
    notes = [n for n in (track or {}).get("notes") or [] if fk.usable(n)]
    return sorted(notes, key=lambda n: n["start_ms"]), bool(cues)


def showing(notes: list[dict], at_ms: int) -> dict | None:
    on = [n for n in notes if n["start_ms"] <= at_ms < n["start_ms"] + n["duration_ms"]]
    return max(on, key=lambda n: n["start_ms"]) if on else None


def words(note: dict, unchecked_label: str) -> str:
    text = fk.plain(note.get("text") or "")
    return f"{text}  ({unchecked_label})" if fk.unchecked(note) else text
