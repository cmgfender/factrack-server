"""Find a movie's or show's ids from its name and year (SPEC Appendix D, steps 3 and 4).

Wikidata first: free, no key, and it links each film and show to its IMDb, TMDB and TVDB ids. With an OpenSubtitles
API key in Settings, a file's hash is tried before the name, which also tells apart remakes with the same title.
"""

from __future__ import annotations

import re
import unicodedata

import httpx

WIKIDATA = "https://www.wikidata.org/w/api.php"
OPENSUBTITLES = "https://api.opensubtitles.com/api/v1"
AGENT = "Factrack-server/0.3 (https://github.com/cmgfender/factrack-server)"
FILM_WORDS = ("film", "movie")
TV_WORDS = ("series", "television", "tv show", "sitcom", "anime", "miniseries", "web series", "soap opera")
# Things whose description says "series" or "television" without being a show: "2003 video game based on the original
# 1978 series" (Battlestar Galactica), "television film", "film series", "episode of …", "first season of …".
NOT_A_SHOW = ("video game", "television film", "tv film", "film series", "book series", "novel series", "episode of",
              "season of")
# Bumped when the rules below change in a way that can undo an earlier match: lookups made by name under older rules
# are made again (service._queue_lookups).
VERSION = 2


def norm(title: str) -> str:
    """Titles compared loosely: case, accents, punctuation, '&' and a leading 'the' don't matter."""
    t = unicodedata.normalize("NFKD", title or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold().replace("&", " and ")
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[4:] if t.startswith("the ") else t


def _in(v, *path: str) -> dict:
    """What an answer holds at these names, or {} when it's anything but an object there."""
    for name in path:
        v = v.get(name) if isinstance(v, dict) else None
    return v if isinstance(v, dict) else {}


def _claim(entity: dict, prop: str) -> list:
    claims = _in(entity, "claims").get(prop)
    found = [_in(c, "mainsnak", "datavalue").get("value") for c in claims if c] if isinstance(claims, list) else []
    return [v for v in found if v is not None]


def _year(entity: dict) -> int | None:
    years = []
    for prop in ("P577", "P580"):  # publication date; start time (a show's first episode)
        for v in _claim(entity, prop):
            m = re.match(r"[+-]?(\d{4})", str(v.get("time") if isinstance(v, dict) else v))
            if m:
                years.append(int(m.group(1)))
    return min(years) if years else None


def _int(v) -> int | None:
    try:
        n = int(str(v))
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def _answer(r: httpx.Response) -> dict:
    """What a catalogue said. A page instead of data (a sign-in page of the network, an ad blocker's) counts as no
    answer: it was a server error, and a title being looked up was given up on until the next scan."""
    r.raise_for_status()
    try:
        body = r.json()
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict) or body.get("error"):  # (Wikidata's "too busy" is a page that says so, not a 503)
        raise httpx.RemoteProtocolError(f"{r.request.url.host} didn't answer like a catalogue", request=r.request)
    return body


def search(title: str, year: int | None = None, kind: str = "movie", client: httpx.Client | None = None) -> list[dict]:
    """Films (kind movie) or shows (kind episode) called this, best first: [{"title", "year", "ids", "description"}]."""
    if not (title or "").strip():
        return []
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        h = {"User-Agent": AGENT}
        r = client.get(WIKIDATA, headers=h, params={"action": "wbsearchentities", "search": title[:200], "language": "en",
                                                     "uselang": "en", "type": "item", "limit": 12, "format": "json"})
        listed = _answer(r).get("search")
        if not isinstance(listed, list):
            raise httpx.RemoteProtocolError("Wikidata didn't answer like a catalogue", request=r.request)
        hits = [x for x in listed if isinstance(x, dict) and isinstance(x.get("id"), str) and x["id"]]
        if not hits:
            return []
        r = client.get(WIKIDATA, headers=h, params={"action": "wbgetentities", "ids": "|".join(x["id"] for x in hits),
                                                     "props": "claims|labels|descriptions", "languages": "en",
                                                     "format": "json"})
        entities = _in(_answer(r), "entities")
    finally:
        if own:
            client.close()
    words = TV_WORDS if kind == "episode" else FILM_WORDS
    out = []
    for x in hits:
        e = _in(entities, x["id"])
        desc = str(_in(e, "descriptions", "en").get("value") or x.get("description") or "")
        if not any(w in desc.lower() for w in words):
            continue
        if kind != "episode" and any(w in desc.lower() for w in ("series", "episode", "season")):
            continue
        if kind == "episode" and any(w in desc.lower() for w in NOT_A_SHOW):
            continue
        ids: dict = {}
        imdb = next((v for v in _claim(e, "P345") if isinstance(v, str) and re.fullmatch(r"tt\d{7,9}", v)), None)
        if imdb:
            ids["imdb"] = imdb
        tmdb = next((_int(v) for v in _claim(e, "P4983" if kind == "episode" else "P4947") if _int(v)), None)
        if tmdb:
            ids["tmdb"] = tmdb
        if kind == "episode":
            tvdb = next((_int(v) for v in _claim(e, "P4835") if _int(v)), None)
            if tvdb:
                ids["tvdb"] = tvdb
        if not ids:
            continue
        label = str(_in(e, "labels", "en").get("value") or x.get("label") or "")
        out.append({"title": label, "year": _year(e), "ids": ids, "description": desc})
    if year:  # the right year first, then the search's own order (Wikidata ranks well-known titles first)
        out.sort(key=lambda c: 0 if c["year"] == year else 1 if c["year"] and abs(c["year"] - year) == 1 else 2)
    return out


def best(candidates: list[dict], title: str, year: int | None, kind: str) -> dict | None:
    """The one candidate that is surely this title: the only one with this name, and with a year, the only one from
    that year (a movie may be a year off, for festival and release dates, when no film of that name is from the year
    itself). None when that isn't certain, whether movie or show ("The Office" is a British and an American sitcom,
    "The Twilight Zone" four shows): the owner picks on the title page, never a guess that writes another title's
    notes into the subtitles."""
    want = norm(title)
    same = [c for c in candidates if norm(c["title"]) == want]
    if year:
        exact = [c for c in same if c["year"] == year]
        near = [c for c in same if c["year"] and abs(c["year"] - year) == 1] if kind == "movie" else []
        same = exact or near
    return same[0] if len(same) == 1 else None


def outdated(hit) -> bool:
    """A match by name made under older, looser rules (before 0.4.8 a show sharing its name with another, or with a
    video game, was taken anyway): it is made again."""
    return (isinstance(hit, dict) and hit.get("by") == "name" and bool(hit.get("ids"))
            and (hit.get("v") or 1) < VERSION)


def by_hash(file_hash: str, size: int, api_key: str, client: httpx.Client | None = None) -> dict | None:
    """OpenSubtitles knows this exact file: {"kind", "ids", "title", "year", "season", "episode"}, or None."""
    if not api_key:
        return None
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        r = client.get(f"{OPENSUBTITLES}/subtitles", params={"moviehash": file_hash},
                       headers={"Api-Key": api_key, "User-Agent": AGENT, "Accept": "application/json"})
        rows = _answer(r).get("data") or []
    finally:
        if own:
            client.close()
    for row in rows if isinstance(rows, list) else []:
        a = row.get("attributes") if isinstance(row, dict) else None
        f = a.get("feature_details") if isinstance(a, dict) else None
        if not isinstance(f, dict) or not a.get("moviehash_match"):
            continue
        if f.get("feature_type") == "Episode" and _int(f.get("parent_imdb_id")):
            return {"kind": "episode", "ids": {"imdb": f"tt{int(f['parent_imdb_id']):07d}"}, "title": f.get("parent_title"),
                    "year": _int(f.get("year")), "season": _int(f.get("season_number")),
                    "episode": _int(f.get("episode_number"))}
        if f.get("feature_type") == "Movie" and _int(f.get("imdb_id")):
            return {"kind": "movie", "ids": {"imdb": f"tt{int(f['imdb_id']):07d}"}, "title": f.get("title"),
                    "year": _int(f.get("year"))}
    return None
