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


def norm(title: str) -> str:
    """Titles compared loosely: case, accents, punctuation, '&' and a leading 'the' don't matter."""
    t = unicodedata.normalize("NFKD", title or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold().replace("&", " and ")
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[4:] if t.startswith("the ") else t


def _claim(entity: dict, prop: str) -> list:
    out = []
    for c in (entity.get("claims") or {}).get(prop) or []:
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if v is not None:
            out.append(v)
    return out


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
        r.raise_for_status()
        hits = [x for x in (r.json().get("search") or []) if isinstance(x, dict) and x.get("id")]
        if not hits:
            return []
        r = client.get(WIKIDATA, headers=h, params={"action": "wbgetentities", "ids": "|".join(x["id"] for x in hits),
                                                     "props": "claims|labels|descriptions", "languages": "en",
                                                     "format": "json"})
        r.raise_for_status()
        entities = r.json().get("entities") or {}
    finally:
        if own:
            client.close()
    words = TV_WORDS if kind == "episode" else FILM_WORDS
    out = []
    for x in hits:
        e = entities.get(x["id"]) or {}
        desc = str(((e.get("descriptions") or {}).get("en") or {}).get("value") or x.get("description") or "")
        if not any(w in desc.lower() for w in words):
            continue
        if kind != "episode" and any(w in desc.lower() for w in ("series", "episode", "season")):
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
        label = str(((e.get("labels") or {}).get("en") or {}).get("value") or x.get("label") or "")
        out.append({"title": label, "year": _year(e), "ids": ids, "description": desc})
    if year:  # the right year first, then the search's own order (Wikidata ranks well-known titles first)
        out.sort(key=lambda c: 0 if c["year"] == year else 1 if c["year"] and abs(c["year"] - year) == 1 else 2)
    return out


def best(candidates: list[dict], title: str, year: int | None, kind: str) -> dict | None:
    """The one candidate that is surely this title: same name, and for a movie with a year, that year (give or take
    one, for festival and release dates). None when that isn't certain: the owner picks on the title page."""
    want = norm(title)
    same = [c for c in candidates if norm(c["title"]) == want]
    if year:
        tol = 1 if kind == "movie" else 0
        same = [c for c in same if c["year"] and abs(c["year"] - year) <= tol]
    elif kind == "movie" and len(same) > 1:
        return None  # two films with this name and no year to tell them apart
    return same[0] if same else None


def by_hash(file_hash: str, size: int, api_key: str, client: httpx.Client | None = None) -> dict | None:
    """OpenSubtitles knows this exact file: {"kind", "ids", "title", "year", "season", "episode"}, or None."""
    if not api_key:
        return None
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        r = client.get(f"{OPENSUBTITLES}/subtitles", params={"moviehash": file_hash},
                       headers={"Api-Key": api_key, "User-Agent": AGENT, "Accept": "application/json"})
        r.raise_for_status()
        rows = r.json().get("data") or []
    finally:
        if own:
            client.close()
    for row in rows:
        a = (row or {}).get("attributes") or {}
        if not a.get("moviehash_match"):
            continue
        f = a.get("feature_details") or {}
        if f.get("feature_type") == "Episode" and _int(f.get("parent_imdb_id")):
            return {"kind": "episode", "ids": {"imdb": f"tt{int(f['parent_imdb_id']):07d}"}, "title": f.get("parent_title"),
                    "year": _int(f.get("year")), "season": _int(f.get("season_number")),
                    "episode": _int(f.get("episode_number"))}
        if f.get("feature_type") == "Movie" and _int(f.get("imdb_id")):
            return {"kind": "movie", "ids": {"imdb": f"tt{int(f['imdb_id']):07d}"}, "title": f.get("title"),
                    "year": _int(f.get("year"))}
    return None
