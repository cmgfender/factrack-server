"""Talk to Plex: sign in, find servers, list libraries and titles, refresh items."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode

import httpx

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
        pin = r.json()
    auth_url = "https://app.plex.tv/auth#?" + urlencode({
        "clientID": client_id, "code": pin["code"], "context[device][product]": PRODUCT,
    })
    return {"id": pin["id"], "code": pin["code"], "auth_url": auth_url}


def check_pin(client_id: str, pin_id: int, transport: httpx.BaseTransport | None = None) -> str | None:
    with httpx.Client(transport=transport, timeout=15) as c:
        r = c.get(f"{PLEX_TV}/api/v2/pins/{pin_id}", headers=plex_headers(client_id))
        r.raise_for_status()
        return r.json().get("authToken") or None


def list_servers(client_id: str, token: str, transport: httpx.BaseTransport | None = None) -> list[dict]:
    with httpx.Client(transport=transport, timeout=15) as c:
        r = c.get(f"{PLEX_TV}/api/v2/resources", params={"includeHttps": 1, "includeRelay": 0},
                  headers=plex_headers(client_id, token))
        r.raise_for_status()
    servers = []
    for res in r.json():
        if "server" not in (res.get("provides") or ""):
            continue
        conns = sorted(res.get("connections") or [], key=lambda c: (not c.get("local"), c.get("relay", False)))
        servers.append({
            "name": res.get("name"),
            "token": res.get("accessToken") or token,
            "connections": [c["uri"] for c in conns],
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

    @property
    def track_key(self) -> str | None:
        if self.kind == "episode":
            show = self.show_imdb or (f"tmdb-{self.show_tmdb}" if self.show_tmdb else None) \
                or (f"tvdb-{self.show_tvdb}" if self.show_tvdb else None)
            if not show or self.season is None or self.episode is None:
                return None
            return f"tv/{show}/s{self.season:02}e{self.episode:02}"
        if self.imdb:
            return f"movies/{self.imdb}"
        return f"movies/tmdb-{self.tmdb}" if self.tmdb else None

    @property
    def label(self) -> str:
        if self.kind == "episode":  # Plex can leave out the numbers (date-based shows, unmatched episodes)
            se = (f"S{self.season:02}E{self.episode:02}" if self.season is not None and self.episode is not None
                  else f"E{self.episode:02}" if self.episode is not None else "")
            return " · ".join(x for x in (" ".join(x for x in (self.show_title or "", se) if x), self.title) if x) or "Episode"
        return f"{self.title} ({self.year})" if self.year else self.title

    def unmatched_reason(self) -> str:
        """Why a title has no track key, and what to do about it."""
        if self.kind == "episode" and (self.season is None or self.episode is None):
            return ("Plex has no season and episode number for this episode, so its notes can't be found. In Plex, check "
                    "the show's episode ordering, or use Fix Match.")
        return ("Plex has no " + ("IMDb, TMDB or TVDB ID for this show" if self.kind == "episode" else "IMDb or TMDB ID for this title")
                + ", so its notes can't be found. In Plex, use Fix Match… and pick the right one.")


def parse_guids(meta: dict) -> dict:
    ids = {}
    for g in meta.get("Guid") or []:
        m = re.match(r"(imdb|tmdb|tvdb)://(.+)", g.get("id", ""))
        if m:
            ids[m.group(1)] = m.group(2)
    legacy = meta.get("guid", "")
    m = re.search(r"imdb://(tt\d+)", legacy)
    if m and "imdb" not in ids:
        ids["imdb"] = m.group(1)
    return ids


def _files(meta: dict) -> list[str]:
    return [p["file"] for m in meta.get("Media") or [] for p in m.get("Part") or [] if p.get("file")]


PLEX_SUB_CODECS = {"srt": "srt", "subrip": "srt", "ass": "ass", "ssa": "ssa", "vtt": "vtt", "webvtt": "vtt"}


def plex_subtitle_streams(meta: dict, plex_file: str | None = None) -> list[dict]:
    """English text subtitles Plex keeps for a file outside the video (its own downloads, e.g. from OpenSubtitles,
    and sidecars it has indexed), best first. Embedded tracks have no key and are read with ffprobe instead.
    Only English-tagged ones count: Factrack's own tracks are tagged zxx/mis, and untagged ones could be anything."""
    out = []
    for m in meta.get("Media") or []:
        for p in m.get("Part") or []:
            if plex_file and p.get("file") != plex_file:
                continue
            for s in p.get("Stream") or []:
                codec = str(s.get("codec") or "").lower()
                lang = str(s.get("languageCode") or s.get("languageTag") or "").lower()
                title = str(s.get("title") or s.get("displayTitle") or "").lower()
                if (s.get("streamType") != 3 or not s.get("key") or codec not in PLEX_SUB_CODECS
                        or s.get("forced") or "forced" in title or "trivia" in title
                        or lang.split("-")[0] not in ("en", "eng")):
                    continue
                out.append({"id": str(s.get("id") or s["key"].rsplit("/", 1)[-1]), "key": s["key"],
                            "ext": PLEX_SUB_CODECS[codec], "lang": lang, "title": s.get("displayTitle") or ""})
    return out


class PlexServer:
    def __init__(self, url: str, token: str, client_id: str, transport: httpx.BaseTransport | None = None,
                 verify: bool = True):
        self.url = url.rstrip("/")
        self.client = httpx.Client(base_url=self.url, headers=plex_headers(client_id, token), timeout=30,
                                   transport=transport, verify=verify)

    def _get(self, path: str, **params) -> dict:
        r = self.client.get(path, params=params)
        r.raise_for_status()
        return r.json().get("MediaContainer", {})

    def identity(self) -> dict:
        mc = self._get("/")
        return {"name": mc.get("friendlyName"), "version": mc.get("version")}

    def libraries(self) -> list[dict]:
        return [
            {"key": d["key"], "title": d["title"], "type": d["type"],
             "locations": [loc["path"] for loc in d.get("Location") or []]}
            for d in self._get("/library/sections").get("Directory", [])
            if d.get("type") in ("movie", "show")
        ]

    def movies(self, section_key: str) -> list[PlexItem]:
        items = []
        for m in self._get(f"/library/sections/{section_key}/all", type=1, includeGuids=1).get("Metadata", []):
            ids = parse_guids(m)
            items.append(PlexItem(
                rating_key=str(m["ratingKey"]), title=m.get("title", ""), year=m.get("year"), kind="movie",
                files=_files(m), imdb=ids.get("imdb"), tmdb=_int(ids.get("tmdb")), thumb=m.get("thumb"),
            ))
        return items

    def episodes(self, section_key: str) -> list[PlexItem]:
        shows = {
            str(s["ratingKey"]): (s.get("title"), parse_guids(s))
            for s in self._get(f"/library/sections/{section_key}/all", type=2, includeGuids=1).get("Metadata", [])
        }
        items = []
        for e in self._get(f"/library/sections/{section_key}/all", type=4, includeGuids=1).get("Metadata", []):
            show_title, show_ids = shows.get(str(e.get("grandparentRatingKey")), (e.get("grandparentTitle"), {}))
            ids = parse_guids(e)
            items.append(PlexItem(
                rating_key=str(e["ratingKey"]), title=e.get("title", ""), year=e.get("year"), kind="episode",
                files=_files(e), imdb=ids.get("imdb"), tmdb=_int(ids.get("tmdb")),
                show_title=show_title, show_imdb=show_ids.get("imdb"), show_tmdb=_int(show_ids.get("tmdb")),
                show_tvdb=_int(show_ids.get("tvdb")),
                season=_int(e.get("parentIndex")), episode=_int(e.get("index")), thumb=e.get("thumb"),
            ))
        return items

    def items(self, library: dict) -> list[PlexItem]:
        return self.movies(library["key"]) if library["type"] == "movie" else self.episodes(library["key"])

    def item(self, rating_key: str) -> dict:
        md = self._get(f"/library/metadata/{rating_key}").get("Metadata", [])
        return md[0] if md else {}

    def download(self, path: str) -> bytes:
        r = self.client.get(path)
        r.raise_for_status()
        return r.content

    def refresh(self, rating_key: str) -> None:
        self.client.put(f"/library/metadata/{rating_key}/refresh").raise_for_status()

    def thumb(self, path: str) -> httpx.Response:
        return self.client.get("/photo/:/transcode", params={"url": path, "width": 200, "height": 300})


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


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
    parts = PurePosixPath(plex_path).parts[1:]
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


def map_path(plex_file: str, mappings: dict[str, str]) -> Path:
    for src in sorted(mappings, key=len, reverse=True):
        if plex_file == src or plex_file.startswith(src.rstrip("/") + "/"):
            return Path(mappings[src] + plex_file[len(src.rstrip("/")):])
    return Path(plex_file)
