"""Talk to Plex: sign in, find servers, list libraries and titles, refresh items."""

from __future__ import annotations

import os
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlencode

import httpx

from .config import TRACK_KEY
from .media import partial_track

PLEX_TV = "https://plex.tv"
PRODUCT = "Factrack"


def plex_headers(client_id: str, token: str | None = None) -> dict:
    h = {
        "Accept": "application/json",
        "X-Plex-Product": PRODUCT,
        "X-Plex-Version": "0.1",
        "X-Plex-Client-Identifier": client_id,
        "X-Plex-Device-Name": "Factrack server",
    }
    if token:
        h["X-Plex-Token"] = token
    return h


def new_client_id() -> str:
    return str(uuid.uuid4())


# ---------- Sign in with Plex (PIN flow) ----------

def create_pin(client_id: str, transport: httpx.BaseTransport | None = None) -> dict:
    with httpx.Client(transport=transport, timeout=15) as c:
        r = c.post(f"{PLEX_TV}/api/v2/pins", params={"strong": "true"}, headers=plex_headers(client_id))
        r.raise_for_status()
        pin = _json(r)
    if not isinstance(pin, dict) or type(pin.get("id")) not in (int, str) or not text(pin.get("code")):
        raise PlexBadAnswer("plex.tv didn't give a sign-in code.")
    auth_url = "https://app.plex.tv/auth#?" + urlencode({
        "clientID": client_id, "code": pin["code"], "context[device][product]": PRODUCT,
    })
    return {"id": pin["id"], "code": pin["code"], "auth_url": auth_url}


def check_pin(client_id: str, pin_id: int, transport: httpx.BaseTransport | None = None) -> str | None:
    with httpx.Client(transport=transport, timeout=15) as c:
        r = c.get(f"{PLEX_TV}/api/v2/pins/{pin_id}", headers=plex_headers(client_id))
        r.raise_for_status()
        body = _json(r)
        return (token(body.get("authToken")) if isinstance(body, dict) else None) or None


def list_servers(client_id: str, signed_in: str, transport: httpx.BaseTransport | None = None) -> list[dict]:
    with httpx.Client(transport=transport, timeout=15) as c:
        r = c.get(f"{PLEX_TV}/api/v2/resources", params={"includeHttps": 1, "includeRelay": 0},
                  headers=plex_headers(client_id, signed_in))
        r.raise_for_status()
    servers = []
    body = _json(r)
    for res in body if isinstance(body, list) else []:
        if not isinstance(res, dict) or "server" not in str(res.get("provides") or ""):
            continue
        conns = sorted(_rows(res, "connections"), key=lambda c: (not c.get("local"), bool(c.get("relay"))))
        servers.append({
            "name": text(res.get("name")) or "Plex server",
            "token": token(res.get("accessToken")) or signed_in,
            "connections": [c["uri"] for c in conns if isinstance(c.get("uri"), str)],
        })
    return servers


# ---------- A Plex Media Server ----------

@dataclass
class PlexItem:
    rating_key: str
    title: str
    year: int | None
    kind: str  # movie | episode
    files: list[str]
    imdb: str | None = None
    tmdb: int | None = None
    tvdb: int | None = None
    show_title: str | None = None
    show_imdb: str | None = None
    show_tmdb: int | None = None
    show_tvdb: int | None = None
    season: int | None = None
    episode: int | None = None
    thumb: str | None = None
    extra: dict = field(default_factory=dict)
    source: str = "plex"  # plex | jellyfin | emby | files: where the title lives (see media_app)

    @property
    def track_key(self) -> str | None:
        if self.kind == "episode":
            show = self.show_imdb or (f"tmdb-{self.show_tmdb}" if self.show_tmdb else None) \
                or (f"tvdb-{self.show_tvdb}" if self.show_tvdb else None)
            if not show or self.season is None or self.episode is None:
                return None
            key = f"tv/{show}/s{self.season:02}e{self.episode:02}"
        else:
            key = f"movies/{self.imdb or f'tmdb-{self.tmdb}'}"
        return key if TRACK_KEY.fullmatch(key) else None  # (a number that can't be right is no match)

    @property
    def label(self) -> str:
        if self.kind == "episode":  # Plex can leave out the numbers (date-based shows, unmatched episodes)
            se = (f"S{self.season:02}E{self.episode:02}" if self.season is not None and self.episode is not None
                  else f"E{self.episode:02}" if self.episode is not None else "")
            return " · ".join(x for x in (" ".join(x for x in (self.show_title or "", se) if x), self.title) if x) or "Episode"
        # (Jellyfin calls a film it has no details for by its folder: "Skyfall (2012)")
        return f"{self.title} ({self.year})" if self.year and not self.title.endswith(f"({self.year})") else self.title

    @property
    def app(self) -> str:
        """The app that plays this title, as people call it."""
        return media_app(self.source)

    def unmatched_reason(self) -> str:
        """Why a title has no track key, and what to do about it."""
        if self.source == "files":
            if self.kind == "episode" and (self.season is None or self.episode is None):
                return ("The file name has no season and episode number (like S01E02), so its facts can't be found. "
                        "Rename the file, or use Fix match below and pick the episode.")
            return ("Factrack couldn't tell which " + ("show" if self.kind == "episode" else "movie") + " this file is. "
                    "Use Fix match below and pick it, or add its IMDb id to the folder name, like {imdb-tt0111161}.")
        fix = "Fix Match" if self.source == "plex" else "Identify"
        if self.kind == "episode" and (self.season is None or self.episode is None):
            return (f"{self.app} has no season and episode number for this episode, so its facts can't be found. In "
                    f"{self.app}, check the show's episode ordering, or use {fix}.")
        return (f"{self.app} has no " + ("IMDb, TMDB or TVDB ID for this show" if self.kind == "episode" else "IMDb or TMDB ID for this title")
                + f", so its facts can't be found. In {self.app}, use {fix}… and pick the right one. If you only just "
                  "added it, wait a few minutes: its facts come by themselves once it's matched.")


MediaItem = PlexItem  # every library's titles use the same shape

APPS = {"plex": "Plex", "jellyfin": "Jellyfin", "emby": "Emby", "files": "your player"}


def media_app(source: str) -> str:
    return APPS.get(source, "your player")


class PlexBadAnswer(httpx.HTTPError):
    """Plex (or something at its address) answered, but not with what Plex sends."""


class LibraryMoved(Exception):
    """Titles went away between two pages of a library, and others may have been missed."""


def in_pages(app: str, fetch, key, size: int, bad=PlexBadAnswer):
    """Every title of a library, a page at a time. fetch(start, size) gives (rows, how many there are or None);
    key(row) is what tells one title from another, None for a row that isn't one.

    Asked for all at once, 30,000 episodes came as one 90 MB answer that took 500 MB to read: a small NAS or a
    Raspberry Pi ran out of memory at every start. But a media app still reading in a new library changes it all the
    time, and each title it adds moves the later ones down. So each page starts at the last title of the one before.
    What was added before that is passed over (the next scan has it). When that title isn't there, some went away and
    others may have moved up unseen: LibraryMoved."""
    start, last, seen, nameless, fewest = 0, None, set(), 0, None
    while True:
        rows, total = fetch(start, size)
        keys = [key(r) for r in rows]
        if last is not None and last not in keys:
            raise LibraryMoved
        after = keys.index(last) + 1 if last is not None else 0
        fresh = [r for r, k in zip(rows[after:], keys[after:]) if k is not None and k not in seen]
        nameless += keys[after:].count(None)
        seen.update(k for k in keys if k is not None)
        yield fresh
        if total is None:  # it may not know pages, and sent everything; or this was the last one
            if len(rows) != size or not fresh:
                return
        else:
            fewest = total if fewest is None else min(fewest, total)
            if start + len(rows) >= total:
                if len(seen) + nameless < fewest:
                    raise LibraryMoved
                return
            if not fresh:
                raise bad(f"{app} stopped after {len(seen)} of {total} titles. Try again.")
        at = max(i for i, k in enumerate(keys) if k is not None)
        start, last = start + at, keys[at]


def whole(app: str, read, bad=PlexBadAnswer):
    """`read` until it gets through without titles going away under it."""
    for _ in range(3):
        try:
            return read()
        except LibraryMoved:
            pass
    raise bad(f"{app}'s library changed while it was being read. Try again.")


def _json(r: httpx.Response):
    try:
        return r.json()
    except (ValueError, RecursionError) as e:
        raise PlexBadAnswer("Plex sent something that isn't Plex data. Is the server address right?") from e


def text(v) -> str:
    """A name, as text: a title or a token of any other kind broke whatever it was put into, much later."""
    return v if isinstance(v, str) else str(v) if type(v) in (int, float) else ""


def token(v) -> str:
    """A sign-in as a server gave it, or "" when it's nothing that could be sent back."""
    return text(v) if text(v).isascii() and text(v).isprintable() else ""


def _rows(container, key: str) -> list[dict]:
    """A list Plex sends (Metadata, Directory, Guid...), keeping only the entries that are objects."""
    rows = container.get(key) if isinstance(container, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def parse_guids(meta: dict) -> dict:
    ids = {}
    for g in _rows(meta, "Guid"):
        m = re.match(r"(imdb|tmdb|tvdb)://(.+)", str(g.get("id") or ""))
        if m and (m.group(1) != "imdb" or re.fullmatch(r"tt\d+", m.group(2))):
            ids[m.group(1)] = m.group(2)
    legacy = str(meta.get("guid") or "")
    m = re.search(r"imdb://(tt\d+)", legacy)
    if m and "imdb" not in ids:
        ids["imdb"] = m.group(1)
    return ids


def optimized_copy(file: str) -> bool:
    """A copy Plex made itself (Optimize), kept in its own "Plex Versions" folder beside the film: not a copy the
    owner keeps, and no place for our files."""
    return "/plex versions/" in file.replace("\\", "/").lower()


def _poster(*refs) -> dict:
    """{"poster": where Plex keeps the first of these pictures}. Only Plex's own library pictures, never a web address."""
    ref = next((r for r in refs if isinstance(r, str) and re.fullmatch(r"/library/[\w/.:-]+", r) and ".." not in r), None)
    return {"poster": ref} if ref else {}


def _files(meta: dict) -> list[str]:
    return [p["file"] for m in _rows(meta, "Media") for p in _rows(m, "Part")
            if isinstance(p.get("file"), str) and p["file"] and not optimized_copy(p["file"])]


def _version_info(meta: dict) -> dict:
    """Keep Plex's Media slots stable. Filtering an unavailable or optimized copy must not renumber the rest."""
    media = meta.get("Media")
    if not isinstance(media, list):
        return {}
    versions = []
    for entry in media:
        parts = entry.get("Part") if isinstance(entry, dict) else None
        files = _files({"Media": [entry]})
        versions.append(files if isinstance(parts, list) and len(files) == len(parts) else [])
    if len(versions) == 1 and len(versions[0]) == 1:
        return {}  # ordinary single file, already in item.files
    ids = [_media_id(m) for m in media]
    return {"plex_versions": versions, "plex_media_ids": ids}


def _media_id(media) -> str | None:
    value = media.get("id") if isinstance(media, dict) else None
    if type(value) not in (int, str):
        return None
    digits = str(value)
    return (digits.lstrip("0") or None) if digits.isascii() and digits.isdecimal() else None


def session_version(item, session: dict) -> int | None:
    """Sessions may contain only the active Media entry. Match its id against the full scan, never its position."""
    ids = item.extra.get("plex_media_ids") if item else None
    media = session.get("Media")
    if not isinstance(ids, list) or not isinstance(media, list) or not all(isinstance(m, dict) for m in media):
        return None
    selected = [m for m in media if m.get("selected") in (1, "1")]
    if len(media) == 1 and "selected" not in media[0]:
        selected = media
    mid = _media_id(selected[0]) if len(selected) == 1 else None
    return ids.index(mid) if mid and ids.count(mid) == 1 else None


def _lengths(meta: dict) -> dict:
    """Each file's running time in ms, as Plex measured it (a film split into parts needs each part's)."""
    return {p["file"]: p["duration"] for m in _rows(meta, "Media") for p in _rows(m, "Part")
            if isinstance(p.get("file"), str) and isinstance(p.get("duration"), int) and p["duration"] > 0
            and not optimized_copy(p["file"])}


PLEX_SUB_CODECS = {"srt": "srt", "subrip": "srt", "ass": "ass", "ssa": "ssa", "vtt": "vtt", "webvtt": "vtt"}


def plex_subtitle_streams(meta: dict, plex_file: str | None = None) -> list[dict]:
    """English text subtitles Plex keeps for a file outside the video (its own downloads, e.g. from OpenSubtitles,
    and sidecars it has indexed), best first. Embedded tracks have no key and are read with ffprobe instead.
    Only English-tagged ones count: Factrack's own tracks are tagged zxx/mis, and untagged ones could be anything."""
    out = []
    for m in _rows(meta, "Media"):
        for p in _rows(m, "Part"):
            if plex_file and p.get("file") != plex_file:
                continue
            # A release name may include the film's own title ("Signs.2002...").
            own = " ".join(text(meta.get(k)) for k in ("title", "grandparentTitle")) + " " + text(p.get("file"))
            for s in _rows(p, "Stream"):
                key = s.get("key")
                codec = text(s.get("codec")).lower()
                lang = text(s.get("languageCode") or s.get("languageTag")).lower()
                if (s.get("streamType") != 3 or not isinstance(key, str) or not key.strip()
                        or codec not in PLEX_SUB_CODECS or s.get("forced")
                        or re.split("[-_]", lang)[0] not in ("en", "eng")):
                    continue
                filename = text(s.get("file")).replace("\\", "/").rsplit("/", 1)[-1]
                labels = (text(s.get("title")), text(s.get("displayTitle")), text(s.get("extendedDisplayTitle")), filename)
                if any(partial_track(label, own) or re.search(r"\bfactrack\b", label, re.I) for label in labels):
                    continue
                out.append({"id": str(s.get("id") or key.rsplit("/", 1)[-1]), "key": key,
                            "ext": PLEX_SUB_CODECS[codec], "lang": lang, "title": labels[1] or labels[0],
                            "revision": (text(s.get("file")), text(s.get("updatedAt")), labels[:3])})
    return out


def own_subtitle_streams(meta: dict, codes: set[str]) -> list[tuple[str, str | None]]:
    """(part id, id of the subtitle file with one of these language codes, or None) for every file of a title.
    Plex may name a code by its other form ("epo" for "eo"), so its short and long forms are both looked at."""
    out = []
    for m in _rows(meta, "Media"):
        for p in _rows(m, "Part"):
            if p.get("id") is None:
                continue
            mine = next((s for s in _rows(p, "Stream") if s.get("streamType") == 3 and s.get("key") and s.get("id") is not None
                         and codes & {str(s.get(k) or "").lower() for k in ("languageCode", "languageTag")}), None)
            out.append((str(p["id"]), str(mine["id"]) if mine else None))
    return out


class PlexServer:
    def __init__(self, url: str, token: str, client_id: str, transport: httpx.BaseTransport | None = None,
                 verify: bool = True):
        self.url = url.rstrip("/")
        try:  # plex.direct addresses carry a real certificate, so check it: the Plex token travels over this link
            verify = verify or httpx.URL(self.url).host.endswith(".plex.direct")
        except Exception:
            pass
        self.client = httpx.Client(base_url=self.url, headers=plex_headers(client_id, token), timeout=30,
                                   transport=transport, verify=verify)

    def _get(self, path: str, **params) -> dict:
        r = self.client.get(path, params=params)
        r.raise_for_status()
        body = _json(r)
        mc = body.get("MediaContainer") if isinstance(body, dict) else None
        if not isinstance(mc, dict):
            raise PlexBadAnswer(f"Plex sent something unexpected for {path}. Is the server address a Plex server?")
        if path == "/library/sections" or (path.startswith("/library/sections/") and path.endswith("/all")):
            # Plex can omit the array on an empty result. An unexpected response must
            # not look like a successful scan of an empty library.
            key = "Directory" if path == "/library/sections" else "Metadata"
            rows = mc.get(key)
            size = _int(mc.get("size"))
            if rows is None and size == 0:
                return mc
            if not isinstance(rows, list) or (size and not rows) or (rows and not any(isinstance(r, dict) for r in rows)):
                raise PlexBadAnswer("Plex returned an incomplete library list. Try again.")
        return mc

    def identity(self) -> dict:
        mc = self._get("/")
        if not any(mc.get(k) for k in ("friendlyName", "machineIdentifier", "version")):
            raise PlexBadAnswer("Plex did not identify a server at this address.")
        return {"name": text(mc.get("friendlyName")) or None, "version": text(mc.get("version")) or None,
                "machine_id": text(mc.get("machineIdentifier"))}

    def libraries(self) -> list[dict]:
        return [
            {"key": str(d["key"]), "title": text(d.get("title")) or f"Library {d['key']}", "type": d["type"],
             "locations": [loc["path"] for loc in _rows(d, "Location") if isinstance(loc.get("path"), str)]}
            for d in _rows(self._get("/library/sections"), "Directory")
            if d.get("type") in ("movie", "show") and d.get("key") is not None
        ]

    def sample_files(self, library: dict) -> list[str]:
        """A few of a library's files, to find its folder by."""
        rows = _rows(self._get(f"/library/sections/{library['key']}/all", type=4 if library["type"] == "show" else 1,
                               **{"X-Plex-Container-Start": 0, "X-Plex-Container-Size": 5}), "Metadata")
        return [f for m in rows[:5] for f in _files(m)]

    PAGE = 500

    def _titles(self, section_key: str, kind: int):
        def fetch(start, size):
            mc = self._get(f"/library/sections/{section_key}/all", type=kind, includeGuids=1,
                           **{"X-Plex-Container-Start": start, "X-Plex-Container-Size": size})
            rows = mc.get("Metadata")
            return rows if isinstance(rows, list) else [], _int(mc.get("totalSize"))
        for rows in in_pages("Plex", fetch, lambda r: str(r["ratingKey"]) if isinstance(r, dict)
                             and r.get("ratingKey") is not None else None, self.PAGE):
            yield from rows

    def movies(self, section_key: str) -> list[PlexItem]:
        return whole("Plex", lambda: self._movies(section_key))

    def episodes(self, section_key: str) -> list[PlexItem]:
        return whole("Plex", lambda: self._episodes(section_key))

    def _movies(self, section_key: str) -> list[PlexItem]:
        items = []
        for m in self._titles(section_key, 1):
            ids = parse_guids(m)
            items.append(PlexItem(
                rating_key=str(m["ratingKey"]), title=text(m.get("title")), year=_int(m.get("year")), kind="movie",
                files=_files(m), imdb=ids.get("imdb"), tmdb=_id(ids.get("tmdb")), thumb=text(m.get("thumb")) or None,
                extra={"lengths": _lengths(m), **_version_info(m), **_poster(m.get("thumb")),
                       **({"edition": m["editionTitle"]} if isinstance(m.get("editionTitle"), str) and m["editionTitle"] else {})},
            ))
        return items

    def _episodes(self, section_key: str) -> list[PlexItem]:
        shows = {str(s["ratingKey"]): (text(s.get("title")), parse_guids(s), s.get("thumb"))
                 for s in self._titles(section_key, 2)}
        items = []
        for e in self._titles(section_key, 4):
            show_title, show_ids, show_thumb = shows.get(str(e.get("grandparentRatingKey")),
                                                         (text(e.get("grandparentTitle")), {}, None))
            ids = parse_guids(e)
            items.append(PlexItem(
                rating_key=str(e["ratingKey"]), title=text(e.get("title")), year=_int(e.get("year")), kind="episode",
                files=_files(e), imdb=ids.get("imdb"), tmdb=_id(ids.get("tmdb")),
                show_title=show_title or None, show_imdb=show_ids.get("imdb"), show_tmdb=_id(show_ids.get("tmdb")),
                show_tvdb=_id(show_ids.get("tvdb")), season=number(e.get("parentIndex")), episode=number(e.get("index")),
                thumb=text(e.get("thumb")) or None,
                extra={"lengths": _lengths(e), **_version_info(e), **_poster(show_thumb, e.get("grandparentThumb"))},
            ))
        return items

    def items(self, library: dict) -> list[PlexItem]:
        return self.movies(library["key"]) if library["type"] == "movie" else self.episodes(library["key"])

    def files_now(self, library_key: str, show: bool) -> dict[str, list[str]]:
        """Every title's files, by its key: `items` without the rest, for a quick comparison."""
        rows = _rows(self._get(f"/library/sections/{library_key}/all", type=4 if show else 1,
                               excludeElements="Genre,Country,Director,Writer,Role,Image,UltraBlurColors",
                               excludeFields="summary,tagline"), "Metadata")
        return {str(m["ratingKey"]): _files(m) for m in rows if m.get("ratingKey") is not None}

    def item(self, rating_key: str) -> dict:
        md = _rows(self._get(f"/library/metadata/{rating_key}"), "Metadata")
        return md[0] if md else {}

    def download(self, path: str) -> bytes:
        r = self.client.get(path)
        r.raise_for_status()
        return r.content

    def refresh(self, rating_key: str) -> None:
        self.client.put(f"/library/metadata/{rating_key}/refresh").raise_for_status()

    def choose_subtitles(self, part_id, stream_id) -> None:
        """Turn on a subtitle track for one file (0: none), as picking it in a Plex app does. Plex remembers it for the
        account this server is signed in with, on every device."""
        self.client.put(f"/library/parts/{part_id}", params={"subtitleStreamID": stream_id, "allParts": 1}).raise_for_status()



def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None


def number(v) -> int | None:
    """A season's or an episode's number. (Below nothing, it's no number at all: no title could be kept under it.)"""
    n = _int(v)
    return n if n is not None and 0 <= n < 100_000 else None


def _id(v) -> int | None:
    n = _int(v)
    return n if n and n > 0 else None


# ---------- Mapping Plex's paths to what this container sees ----------

def _ci_join(root: Path, parts: tuple[str, ...]) -> Path | None:
    """Join path parts onto root, matching each folder name case-insensitively."""
    cur = root
    for part in parts:
        exact = cur / part
        if exact.is_dir():
            cur = exact
            continue
        try:
            match = next((c for c in cur.iterdir() if c.is_dir() and c.name.lower() == part.lower()), None)
        except OSError:
            return None
        if match is None:
            return None
        cur = match
    return cur


def suggest_mapping(plex_path: str, roots: list[str]) -> str | None:
    """Plex says /movies, we have /media/Movies: find which of our folders is the same place.

    Tries the path as-is, then each tail of the Plex path under each of our media roots
    (folder names compared case-insensitively).
    """
    if Path(plex_path).is_dir():
        return plex_path
    parts = (PureWindowsPath if _windows(plex_path) else PurePosixPath)(plex_path).parts[1:]
    for root in roots:
        rp = Path(root)
        if not rp.is_dir():
            continue
        for i in range(len(parts)):
            found = _ci_join(rp, parts[i:])
            if found:
                return str(found)
        if parts and rp.name.lower() == parts[-1].lower():
            return str(rp)
    return None


FOLDERS_TRIED = 1000   # enough for any layout of shares, and still quick
LIBRARY_FOLDERS = 150  # a folder with more folders than this is a library itself: its titles aren't looked into


def find_mapping(location: str, samples: list[str], roots: list[str]) -> str | None:
    """`suggest_mapping`, checked with a few of the library's own files. Names alone often differ (Jellyfin's Docker
    image has /data/tvshows where the share is called TV) or meet the wrong folder (a second Movies share), but the
    folder that holds the very same files is the right one."""
    named = suggest_mapping(location, roots)
    windows = _windows(location)
    base = location.replace("\\", "/").rstrip("/") if windows else location.rstrip("/")
    tails = []
    for path in samples:
        path = path.replace("\\", "/") if windows else path
        if path.lower().startswith(base.lower() + "/") if windows else path.startswith(base + "/"):
            tails.append(path[len(base) + 1:])
    if not tails:
        return named

    def holds(folder: str) -> bool:
        try:
            return any(map_path(f"{folder}/{tail}", {}).is_file() for tail in tails)
        except OSError:
            return False

    if named and holds(named):
        return named
    level, tried = [r for r in roots if Path(r).is_dir()], 0
    for _ in range(4):  # /media, then /media/data, /media/data/media and /media/data/media/tv
        below = []
        for folder in level:
            if (tried := tried + 1) > FOLDERS_TRIED:
                return named
            if holds(folder):
                return folder
            try:
                with os.scandir(folder) as entries:
                    inside = sorted(e.path for e in entries if not e.name.startswith((".", "@", "#")) and e.is_dir())
            except OSError:
                continue
            below += inside if len(inside) <= LIBRARY_FOLDERS else []
        level = below
    return named


_WINDOWS = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")  # D:\Movies or \\nas\share


def _windows(path: str) -> bool:
    """A path from a media server running on Windows."""
    return bool(_WINDOWS.match(path))


def map_path(plex_file: str, mappings: dict[str, str]) -> Path:
    """Where a file the media app names is in this container. A media server on Windows names files like
    D:\\Movies\\Heat.mkv: its folder is matched whatever the slashes and letter case, and the rest of the path is
    joined with forward slashes. A media server on a Mac names "Amélie" with the accent as a separate character
    (decomposed), while a NAS share usually keeps it composed: the file is found under whichever form is there."""
    p = _map(plex_file, mappings)
    if str(p).isascii():
        return p
    # A share can mix forms in one path. On macOS both spellings can even open the same file,
    # but glob matches the stored name literally when finding subtitles and checking for changes.
    try:
        resolved = Path()
        for part in p.parts:
            resolved /= part if part.isascii() else _disk_name(resolved, part)
        if resolved != p and resolved.exists():
            return resolved
    except (OSError, ValueError):
        pass
    return p


def _disk_name(parent: Path, part: str) -> str:
    names = dict.fromkeys((part, unicodedata.normalize("NFC", part), unicodedata.normalize("NFD", part)))
    if len(names) == 1:
        return part
    found = [name for name in names if (parent / name).exists()]
    if not found:
        return part
    first = found[0]
    # On Linux these can be distinct films. Only consult the directory
    # when two spellings open the same file, and prefer an exact entry even for hard links.
    if any((parent / first).samefile(parent / other) for other in found[1:]):
        with os.scandir(parent) as entries:
            stored = {e.name for e in entries if e.name in names}
        return next((name for name in found if name in stored), first)
    return first


def _map(plex_file: str, mappings: dict[str, str]) -> Path:
    win = _windows(plex_file)
    for src in sorted(mappings, key=len, reverse=True):
        if win:
            a, b = plex_file.replace("\\", "/"), src.replace("\\", "/").rstrip("/")
            if b and (a.lower() == b.lower() or a.lower().startswith(b.lower() + "/")):
                return Path(mappings[src].rstrip("/") + a[len(b):])
        elif plex_file == src or plex_file.startswith(src.rstrip("/") + "/"):
            return Path(mappings[src] + plex_file[len(src.rstrip("/")):])
    return Path(plex_file)
