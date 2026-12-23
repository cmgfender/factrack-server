"""A fake but realistic world for end-to-end tests: Plex, plex.tv, Wikipedia, the community repo and an AI.

Real video files (made with ffmpeg) and real subtitle handling; only network services are simulated.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from urllib.parse import parse_qs

import httpx

from factrack.generate import GENERATE_SYSTEM, VERIFY_SYSTEM
from factrack.srt import Cue, write_srt

LINES = [
    (8, "Welcome to Gull Rock, Mr. Hale."),
    (35, "The last keeper left in a hurry."),
    (70, "Nobody stays out here past October."),
    (110, "Light the lamp before the ferry comes in."),
    (150, "You hear that? The foghorn's off again."),
    (195, "My father built this tower in 1898."),
    (240, "Don't go down to the lower rooms."),
    (290, "The storm's coming in from the east."),
    (340, "I always knew the old map was a fake."),
    (395, "Get to the boat. Now!"),
    (450, "The light is still burning."),
    (520, "Some say he's still out there, keeping watch."),
]

ARTICLE = """The Lighthouse Keeper is a 1994 American mystery film directed by Ruth Calder.
Production
Principal photography took place over six weeks at the Pemaquid Point Light in Bristol, Maine, in the autumn of 1993.
The production built a full-scale replica of the lamp room on a soundstage in Wilmington, North Carolina, because the real lamp room was too small for the camera crew.
Calder cast Thomas Hale after seeing him in a regional theater production of Moby-Dick in Portland.
The storm sequence was filmed using four rain towers and two jet engines borrowed from a local airfield.
The prop map that appears in the final act was hand-painted by the director's sister, the artist Ellen Calder.
Music
The score was composed by Marcus Bellweather and recorded with a 40-piece orchestra in a converted church.
Reception
The film opened to modest box office returns but later developed a cult following on home video."""

AI_NOTES = {"notes": [
    {"cue": 1, "quote": "Welcome to Gull Rock", "source": "S1", "category": "location",
     "text": "Gull Rock is really Pemaquid Point Light in Maine, where the crew filmed for six weeks in autumn 1993.",
     "evidence": "Principal photography took place over six weeks at the Pemaquid Point Light in Bristol, Maine, in the autumn of 1993."},
    {"cue": 4, "quote": "Light the lamp before the ferry", "source": "S1", "category": "production",
     "text": "This lamp room is a soundstage copy in North Carolina. The real one couldn't fit a camera crew.",
     "evidence": "The production built a full-scale replica of the lamp room on a soundstage in Wilmington, North Carolina, because the real lamp room was too small for the camera crew."},
    {"cue": 6, "quote": "My father built this tower", "source": "S1", "category": "cast",
     "text": "The director found Thomas Hale on stage in Portland, playing in Moby-Dick.",
     "evidence": "Calder cast Thomas Hale after seeing him in a regional theater production of Moby-Dick in Portland."},
    {"cue": 8, "quote": "The storm's coming in from the east", "source": "S1", "category": "production",
     "text": "To make this storm, the crew used four rain towers plus a pair of jet engines on loan from a nearby airfield.",
     "evidence": "The storm sequence was filmed using four rain towers and two jet engines borrowed from a local airfield."},
    {"cue": 9, "quote": "old map was a fake", "source": "S1", "category": "production",
     "text": "The director's sister, artist Ellen Calder, hand-painted this map.",
     "evidence": "The prop map that appears in the final act was hand-painted by the director's sister, the artist Ellen Calder."},
    {"cue": 10, "quote": "Get to the boat", "source": "S1", "category": "production",
     "text": "This escape was shot in a single take on the last day of filming.",
     "evidence": "The escape scene was shot in a single take on the final day of the shoot."},  # invented
    {"cue": 11, "quote": "a line that isn't there", "source": "S1", "category": "music",
     "text": "The score was recorded in a converted church by a 40-piece orchestra.",
     "evidence": "The score was composed by Marcus Bellweather and recorded with a 40-piece orchestra in a converted church."},  # bad anchor
    {"cue": 12, "quote": "keeping watch", "source": "S1", "category": "reception",
     "text": "It flopped in theaters, then became one of the best-selling VHS tapes of 1995.",
     "evidence": "The film opened to modest box office returns but later developed a cult following on home video."},  # overclaims
]}
AI_VERDICTS = {"results": [
    {"id": "n01", "supported": True}, {"id": "n02", "supported": True}, {"id": "n03", "supported": True},
    {"id": "n04", "supported": True}, {"id": "n05", "supported": True},
    {"id": "n08", "supported": False, "reason": "The source says it found a cult following, not best-selling VHS."},
]}

COMMUNITY_TRACK = {
    "format": "factrack-bundle/0.2", "title": "Harbor Lights", "ids": {"imdb": "tt9000002"}, "license": "CC-BY-SA-4.0",
    "reference": {"runtime_ms": 560000}, "official": ["c2", "c1"],
    "notes": [
        {"id": "c1", "start_ms": 35000, "duration_ms": 8000,
         "anchor": {"text": "The last keeper left in a hurry.", "cue_start_ms": 35000}, "lang": "en",
         "text": "Every exterior was shot on Monhegan Island, reachable only by ferry.", "category": "location",
         "sources": [{"name": "Wikipedia: Harbor Lights", "url": "https://en.wikipedia.org/w/index.php?oldid=555",
                      "quote": "All exterior scenes were filmed on Monhegan Island, which is accessible only by ferry."}],
         "origin": "human", "reviewed": True},
        {"id": "c2", "start_ms": 290000, "duration_ms": 8000,
         "anchor": {"text": "The storm's coming in from the east.", "cue_start_ms": 290000}, "lang": "en",
         "text": "The cast wore wetsuits under their costumes for this whole sequence.", "category": "production",
         "sources": [{"name": "Wikipedia: Harbor Lights", "url": "https://en.wikipedia.org/w/index.php?oldid=555",
                      "quote": "Actors wore wetsuits beneath their costumes throughout the storm sequence."}],
         "origin": "human", "reviewed": True},
    ],
}

# A second note repository (someone's own), timed on a copy 5 s longer at the start than the default repository's.
# It repeats c2 in its own words (the default repository wins that id) and adds one note of its own.
FRIEND_TRACK = {
    "format": "factrack-bundle/0.2", "title": "Harbor Lights", "ids": {"imdb": "tt9000002"}, "license": "CC-BY-SA-4.0",
    "reference": {"runtime_ms": 565000}, "official": ["f1", "c2"],
    "notes": [
        {"id": "f1", "start_ms": 155000, "duration_ms": 8000,
         "anchor": {"text": "You hear that? The foghorn's off again.", "cue_start_ms": 155000}, "lang": "en",
         "text": "The foghorn changes pitch between this shot and the next.", "category": "continuity",
         "sources": [{"name": "Wikipedia: Harbor Lights", "url": "https://en.wikipedia.org/w/index.php?oldid=555",
                      "quote": "The foghorn's pitch differs between consecutive shots."}],
         "origin": "human", "reviewed": True},
        {"id": "c2", "start_ms": 295000, "duration_ms": 8000,
         "anchor": {"text": "The storm's coming in from the east.", "cue_start_ms": 295000}, "lang": "en",
         "text": "A different wording of the wetsuit note.", "category": "production",
         "sources": [], "origin": "human", "reviewed": True},
    ],
}

PLEX_URL = "http://192.168.1.10:32400"


def cues(shift_s: int = 0) -> list[Cue]:
    return [Cue(i, (t + shift_s) * 1000, (t + shift_s) * 1000 + 3200, text) for i, (t, text) in enumerate(LINES, 1)]


def make_media(root: Path) -> dict:
    movies = root / "media" / "Movies"
    a = movies / "The Lighthouse Keeper (1994)"
    b = movies / "Harbor Lights (1996)"
    c = movies / "Fogbound (2001)"
    for d in (a, b, c):
        d.mkdir(parents=True, exist_ok=True)
    srt = root / "lines.srt"
    write_srt(cues(), srt)
    # A: subtitles embedded inside the MKV
    _video(a / "The Lighthouse Keeper (1994).mkv", srt)
    # B: sidecar subtitles, and this copy has 12 extra seconds at the start
    _video(b / "Harbor Lights (1996).mkv", None)
    write_srt(cues(12), b / "Harbor Lights (1996).en.srt")
    # C: no subtitles at all
    _video(c / "Fogbound (2001).mkv", None)
    return {"media": root / "media"}


def _video(path: Path, srt: Path | None) -> None:
    if path.exists():
        return
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x223344:s=64x36:r=1:d=570"]
    if srt:
        cmd += ["-i", str(srt), "-map", "0", "-map", "1", "-c:s", "srt", "-metadata:s:s:0", "language=eng"]
    subprocess.run(cmd + [str(path)], check=True)


PIXEL = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000"
                      "000c49444154789c6338e0a0000002e401218125c8c80000000049454e44ae426082")


def _movie(key, title, year, imdb, file):
    return {"ratingKey": key, "title": title, "year": year, "thumb": f"/library/metadata/{key}/thumb/1", "Guid": [{"id": f"imdb://{imdb}"}],
            "Media": [{"Part": [{"file": file}]}]}


class World:
    def __init__(self):
        self.pin_checks = 0
        self.refreshed: list[str] = []
        self.requests: list[str] = []
        self.sessions: list[dict] = []  # what players are playing now (Plex /status/sessions)

    # Plex, plex.tv
    def plex(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(f"{req.method} {req.url}")
        host, path = req.url.host, req.url.path
        if host == "plex.tv":
            if path == "/api/v2/pins" and req.method == "POST":
                return httpx.Response(201, json={"id": 4242, "code": "FACT"})
            if path == "/api/v2/pins/4242":
                self.pin_checks += 1
                return httpx.Response(200, json={"id": 4242, "authToken": "user-token" if self.pin_checks > 1 else None})
            if path == "/api/v2/resources":
                return httpx.Response(200, json=[
                    {"name": "Tower", "provides": "server", "accessToken": "server-token",
                     "connections": [{"uri": "https://plex.example.invalid:32400", "local": False},
                                     {"uri": PLEX_URL, "local": True}]},
                    {"name": "Living room TV", "provides": "player", "connections": []},
                ])
        if host == "plex.example.invalid":
            raise httpx.ConnectError("unreachable")
        if host == "192.168.1.10":
            if req.headers.get("X-Plex-Token") != "server-token":
                return httpx.Response(401)
            if path == "/":
                return httpx.Response(200, json={"MediaContainer": {"friendlyName": "Tower", "version": "1.41.3"}})
            if path == "/library/sections":
                return httpx.Response(200, json={"MediaContainer": {"Directory": [
                    {"key": "1", "title": "Movies", "type": "movie", "Location": [{"path": "/movies"}]},
                    {"key": "2", "title": "TV Shows", "type": "show", "Location": [{"path": "/tv"}]},
                    {"key": "3", "title": "Music", "type": "artist", "Location": [{"path": "/music"}]},
                ]}})
            if path == "/library/sections/1/all":
                if getattr(self, "fail_library_once", False):
                    self.fail_library_once = False
                    raise httpx.ReadTimeout("Library unavailable")
                return httpx.Response(200, json={"MediaContainer": {"Metadata": [
                    _movie("101", "The Lighthouse Keeper", 1994, "tt9000001",
                           "/movies/The Lighthouse Keeper (1994)/The Lighthouse Keeper (1994).mkv"),
                    _movie("102", "Harbor Lights", 1996, "tt9000002", "/movies/Harbor Lights (1996)/Harbor Lights (1996).mkv"),
                    _movie("103", "Fogbound", 2001, "tt9000003", "/movies/Fogbound (2001)/Fogbound (2001).mkv"),
                ]}})
            if path == "/photo/:/transcode":  # one title has artwork, the rest answer that there is none
                return httpx.Response(200, content=PIXEL) if "/101/" in req.url.params["url"] else httpx.Response(404)
            if path == "/status/sessions":
                return httpx.Response(200, json={"MediaContainer": {"size": len(self.sessions), "Metadata": self.sessions}})
            if path.endswith("/refresh") and req.method == "PUT":
                self.refreshed.append(path.split("/")[3])
                return httpx.Response(200)
        return httpx.Response(404)

    # Wikipedia, Wikidata, community repo
    def web(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(f"{req.method} {req.url}")
        host, q = req.url.host, {k: v[0] for k, v in parse_qs(req.url.query.decode()).items()}
        if host == "www.wikidata.org":
            if q.get("list") == "search":
                hit = q["srsearch"].endswith("tt9000001")
                return httpx.Response(200, json={"query": {"search": [{"title": "Q901"}] if hit else []}})
            if q.get("action") == "wbgetentities":
                return httpx.Response(200, json={"entities": {"Q901": {"sitelinks": {"enwiki": {"title": "The Lighthouse Keeper (film)"}}}}})
        if host == "en.wikipedia.org":
            if q.get("list") == "search":
                return httpx.Response(200, json={"query": {"search": []}})
            if "extracts" in q.get("prop", ""):
                return httpx.Response(200, json={"query": {"pages": {"77": {
                    "title": "The Lighthouse Keeper (film)", "extract": ARTICLE, "revisions": [{"revid": 1188000123}]}}}})
        if host == "raw.githubusercontent.com":
            friend = req.url.path.startswith("/friend/notes/")
            if req.url.path.endswith("/movies/tt9000002/bundle.json"):
                return httpx.Response(200, json=FRIEND_TRACK if friend else COMMUNITY_TRACK)
            if req.url.path.endswith("/index.json"):
                if friend:  # an older repository that grades nothing (the server grades it, SPEC 3.8)
                    return httpx.Response(200, json={"titles": [{"path": "movies/tt9000002"}]})
                return httpx.Response(200, json={"format": "factrack-index/0.2", "titles": [
                    {"path": "movies/tt9000002", "title": "T", "quality": {"en": "silver"}}]})
            if req.url.path.endswith("/movies/tt9000002/quality.json") and not friend:
                return httpx.Response(200, json={"en": {"tier": "silver", "next": [
                    {"need": "master-coverage", "window_ms": 300000, "have": 0.62, "want": 0.8},
                    {"need": "gap", "from_ms": 5224000, "to_ms": 6307000, "longest_ms": 900000}]}})
            return httpx.Response(404, text="404: Not Found")
        return httpx.Response(404)


class FakeAI:
    model = "fake-model"

    def __init__(self):
        self.calls = 0

    def complete(self, system: str, user: str) -> str:
        self.calls += 1
        if system == GENERATE_SYSTEM:
            return json.dumps(AI_NOTES)
        if system == VERIFY_SYSTEM:
            return json.dumps(AI_VERDICTS)
        return "OK"
