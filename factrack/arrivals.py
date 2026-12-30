"""Word from the programs around a media server that a title came, changed or started playing: Radarr, Sonarr, Seerr
(Overseerr, Jellyseerr), Tautulli and Bazarr. One address in Settings takes them all; what arrives says who sent it.

Radarr and Sonarr speak up a moment before the media server has read the new file, so with Plex, Jellyfin or Emby the
library is looked at a few times over the next quarter of an hour (Soon) instead of once at once.
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field

from .folders import tail, told

NAMES_KEPT_S = 3600  # how long a file somebody named is looked for in the library
MAX_NAMES = 5000
# What Radarr and Sonarr call an import or upgrade ("Download"), and the rest that changes files
FILE_EVENTS = {"Download", "ImportComplete", "Rename", "MovieFileDelete", "EpisodeFileDelete", "MovieDelete", "SeriesDelete"}
# For Tautulli's own message boxes (Settings shows it to copy): only what is needed, nobody's name
TAUTULLI = '{"action": "{action}", "rating_key": "{rating_key}"}'


@dataclass
class News:
    app: str = ""    # who sent it, for the log; empty when it isn't something we know
    event: str = ""
    look: bool = False  # the library or the folders may hold something new
    files: dict = field(default_factory=dict)  # folders.told(): the files it is about, and what they are when it said
    playing: str = ""  # the Plex id of a title that started playing


def _word(value) -> str:
    return value[:40] if isinstance(value, str) else ""


def read(body: bytes) -> News:
    """What a message says. Anything else, or anything odd, is a News with no app."""
    text = body.decode("utf-8", "replace").strip()
    # Bazarr can't send JSON: its command after a download hands over the video's path, and nothing else.
    if re.match(r"(?:/|\\\\|[A-Za-z]:[\\/])", text) and "\n" not in text and len(text) <= 4096:
        return News("Bazarr", "subtitles", True, told({"eventType": "Download", "movieFile": {"path": text}}))
    try:
        said = json.loads(text)
    except (ValueError, RecursionError):
        return News()
    if not isinstance(said, dict):
        return News()
    if "eventType" in said:
        event = _word(said["eventType"])
        files = told(said) if event in FILE_EVENTS else {}
        return News(_word(said.get("instanceName")) or "Radarr/Sonarr", event, event in FILE_EVENTS, files)
    if "notification_type" in said:
        event = _word(said["notification_type"])
        return News("Seerr", event, event == "MEDIA_AVAILABLE")
    if "action" in said and "rating_key" in said:
        event, key = _word(said["action"]), str(said["rating_key"])
        playing = key if event in ("play", "resume") and re.fullmatch(r"[0-9]{1,20}", key) else ""
        return News("Tautulli", event, event == "created", {}, playing)
    return News()


class Soon:
    """When to look at the media server's library again before the next regular look, and the files to look for."""

    AFTER_S = (20, 90, 300, 900)

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._turn = threading.Condition()
        self._due: list[float] = []
        self._names: dict[str, tuple[float, int, dict]] = {}
        self._sequence = 0

    def tell(self, names=()) -> None:
        with self._turn:
            now = self.clock()
            self._sequence += 1
            for name in names:
                hit = names[name] if isinstance(names, dict) else {}
                path = hit.get("path") or name
                if path in self._names or len(self._names) < MAX_NAMES:
                    self._names[path] = (now, self._sequence, hit)
            # (a season pack sends one message per episode: they must not keep putting the first look off)
            first = self._due[:1] if self._due and self._due[0] <= now + self.AFTER_S[0] else [now + self.AFTER_S[0]]
            self._due = first + [now + s for s in self.AFTER_S[1:]]
            self._turn.notify_all()

    def wait(self, seconds: float) -> bool:
        """Sleep until the next regular look. True when woken before it, for one of these."""
        with self._turn:
            until = self.clock() + seconds
            while True:
                now = self.clock()
                if self._due and self._due[0] <= now:
                    self._due = [d for d in self._due if d > now]
                    return True
                if now >= until:
                    return False
                self._turn.wait(min([until, *self._due[:1]]) - now)

    def snapshot(self) -> tuple[dict[str, dict], int]:
        with self._turn:
            oldest = self.clock() - NAMES_KEPT_S
            self._names = {n: entry for n, entry in self._names.items() if entry[0] >= oldest}
            return {path: entry[2] for path, entry in self._names.items()}, self._sequence

    def names(self) -> set[str]:
        return {tail(path) for path in self.snapshot()[0]}

    def found(self, names, through: int | None = None) -> None:
        """A second download for the same path during a scan still deserves its own look."""
        with self._turn:
            if through is None:
                # Callers using names() only have folder/file pairs.
                names = [p for p in self._names if p in names or tail(p) in names]
            for name in names:
                if name in self._names and (through is None or self._names[name][1] <= through):
                    del self._names[name]

    def clear(self) -> None:
        """Another library, or a restored one: what was said about the old one's files means nothing there."""
        with self._turn:
            self._due, self._names = [], {}
