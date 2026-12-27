"""Fetch the source material notes are allowed to draw from."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx

log = logging.getLogger("factrack")


def _user_agent() -> str:
    """Wikimedia's User-Agent policy asks for a name, version and a way to reach whoever runs the tool."""
    from .logs import version
    return f"factrack-server/{version()} (+https://github.com/cmgfender/factrack-server)"


USER_AGENT = _user_agent()
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"


@dataclass
class Source:
    id: str  # short label the model cites, e.g. "S1"
    name: str  # human name, e.g. "Wikipedia: The Shawshank Redemption"
    url: str | None
    text: str
    revision_url: str | None = None  # link to the exact version the notes were checked against
    retrieved: str | None = None  # YYYY-MM-DD

    def proof(self, quote: str) -> dict:
        p = {"name": self.name, "url": self.revision_url or self.url or "", "quote": quote}
        if self.retrieved:
            p["retrieved"] = self.retrieved
        return p


class NoAnswer(httpx.HTTPError):
    """Wikipedia (or Wikidata, which finds the article) didn't answer, or not with data. Never "no article": a title
    that had one was given up on."""


def _get(client: httpx.Client, url: str, params: dict) -> dict:
    try:
        r = client.get(url, params={**params, "format": "json"})
        r.raise_for_status()
        said = r.json()
    except (httpx.HTTPError, ValueError) as e:
        log.info("%s didn't answer: %s: %s", httpx.URL(url).host, type(e).__name__, str(e)[:200])
        said = None
    if not isinstance(said, dict) or "error" in said:  # (too busy is an answer with an error in it)
        raise NoAnswer("Wikipedia didn't answer, so the AI has nothing to write facts from. Try again in a few minutes.")
    return said


def wikipedia_title_for_imdb(client: httpx.Client, imdb_id: str) -> str | None:
    """Use Wikidata's IMDb ID property (P345) to find the exact English article."""
    data = _get(client, WIKIDATA_API, {
        "action": "query", "list": "search", "srsearch": f"haswbstatement:P345={imdb_id}",
    })
    hits = data.get("query", {}).get("search", [])
    if not hits:
        return None
    qid = hits[0]["title"]
    ent = _get(client, WIKIDATA_API, {
        "action": "wbgetentities", "ids": qid, "props": "sitelinks", "sitefilter": "enwiki",
    })
    link = ent.get("entities", {}).get(qid, {}).get("sitelinks", {}).get("enwiki")
    return link["title"] if link else None


def wikipedia_search(client: httpx.Client, query: str) -> str | None:
    data = _get(client, WIKIPEDIA_API, {"action": "query", "list": "search", "srsearch": query, "srlimit": 1})
    hits = data.get("query", {}).get("search", [])
    return hits[0]["title"] if hits else None


def wikipedia_article(client: httpx.Client, title: str) -> tuple[str, str, int | None]:
    data = _get(client, WIKIPEDIA_API, {
        "action": "query", "prop": "extracts|revisions", "rvprop": "ids", "explaintext": 1, "redirects": 1,
        "titles": title,
    })
    page = next(iter((data.get("query", {}).get("pages") or {"": {}}).values()))
    final_title = page.get("title", title)
    revs = page.get("revisions") or [{}]
    return final_title, page.get("extract", ""), revs[0].get("revid")


def wikipedia_hits(client: httpx.Client, query: str, limit: int = 5) -> list[str]:
    data = _get(client, WIKIPEDIA_API, {"action": "query", "list": "search", "srsearch": query, "srlimit": limit})
    return [h["title"] for h in data.get("query", {}).get("search", []) if h.get("title")]


def _base_title(title: str) -> str:
    """"Ozymandias (Breaking Bad)" -> "ozymandias": the article's name without its disambiguation."""
    import re
    return re.sub(r"\s+", " ", re.sub(r"\s*\([^)]*\)\s*$", "", title)).strip().casefold()


def _about_show(client: httpx.Client, title: str, show: str) -> bool:
    """The article's opening names the show (an episode article titled just "The Nightman Cometh")."""
    data = _get(client, WIKIPEDIA_API, {"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1,
                                        "redirects": 1, "titles": title})
    page = next(iter((data.get("query", {}).get("pages") or {"": {}}).values()))
    return show.casefold() in (page.get("extract") or "")[:1500].casefold()


def episode_page(client: httpx.Client, show: str, episode_title: str, season: int | None,
                 show_imdb: str | None, episode_imdb: str | None = None) -> str | None:
    """The episode's own article, else its season's, else the show's. The episode's article is found by its IMDb id
    (Wikidata), else by a search hit named like the episode ("Pilot (Breaking Bad)", or "The Nightman Cometh" when
    its opening names the show), so an obscure episode never picks up an unrelated article."""
    if episode_imdb:
        found = wikipedia_title_for_imdb(client, episode_imdb)
        if found:
            return found
    want = _base_title(episode_title)
    if want:
        for hit in wikipedia_hits(client, f"{episode_title} ({show} episode)"):
            if _base_title(hit) != want:
                continue
            if show.casefold() in hit.casefold() or _about_show(client, hit, show):
                return hit
    if season is not None:
        hit = wikipedia_search(client, f"{show} season {season}")
        if hit and show.casefold() in hit.casefold():
            return hit
    return wikipedia_title_for_imdb(client, show_imdb) if show_imdb else wikipedia_search(client, f"{show} TV series")


def fetch_wikipedia(imdb_id: str | None, title: str | None, client: httpx.Client | None = None,
                    episode: dict | None = None) -> Source | None:
    """The film's Wikipedia article (by IMDb ID, else by title). For a TV episode pass
    episode={"show", "title", "season", "show_imdb", "imdb" (the episode's own IMDb id, if Plex has one)}."""
    own = client is None
    client = client or httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True)
    try:
        if episode:
            page = episode_page(client, episode["show"], episode["title"], episode.get("season"),
                                episode.get("show_imdb"), episode.get("imdb"))
        else:
            page = wikipedia_title_for_imdb(client, imdb_id) if imdb_id else None
        if not page and title and not episode:
            page = wikipedia_search(client, f"{title} film")
        if not page:
            return None
        final_title, text, revid = wikipedia_article(client, page)
        if not text.strip():
            return None
        url = "https://en.wikipedia.org/wiki/" + final_title.replace(" ", "_")
        rev_url = f"https://en.wikipedia.org/w/index.php?oldid={revid}" if revid else None
        return Source("", f"Wikipedia: {final_title}", url, text, revision_url=rev_url,
                      retrieved=date.today().isoformat())
    finally:
        if own:
            client.close()


def load_file_source(path: str | Path) -> Source:
    """A text file the user saved themselves (e.g. a copied interview or article).

    An optional first line `URL: https://...` sets the source link.
    """
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    url = None
    first, _, rest = text.partition("\n")
    if first.lower().startswith("url:"):
        url, text = first[4:].strip(), rest
    return Source("", p.stem, url, text, retrieved=date.fromtimestamp(p.stat().st_mtime).isoformat())


def number_sources(sources: list[Source]) -> list[Source]:
    for i, s in enumerate(sources, 1):
        s.id = f"S{i}"
    return sources
