"""Browse published tracks without sending a library, file names or searches to a provider."""
import re
import unicodedata
from collections import defaultdict
from typing import NamedTuple

from . import factrack_client as client
from . import title


class Entry(NamedTuple):
    key: str
    name: str
    count: int
    provider_id: str
    season: object = None
    episode: object = None

    @property
    def code(self):
        return "" if self.season is None else f"S{self.season:02}E{self.episode:02}"


def parse(index, server=False):
    """Use the canonical key. The server's summaries need not have an episode field."""
    rows = index.get("tracks" if server else "titles") if isinstance(index, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Unrecognized Factrack catalog")
    entries = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("id" if server else "path")
        name = title.safe_text(row.get("title")).strip()
        count = row.get("notes")
        if not isinstance(key, str) or not name or type(count) is not int or count < 1:
            continue
        match = re.fullmatch(r"movies/([^/]+)|tv/([^/]+)/s([0-9]{2,5})e([0-9]{2,5})", key)
        if not match:
            continue
        movie, show, s, e = match.groups()
        season, episode = (int(s), int(e)) if show else (None, None)
        try:
            if key != client.title_path(movie or show, season, episode):
                continue
        except ValueError:
            continue
        entries[key] = Entry(key, name, count, movie or show, season, episode)
    if rows and not entries:
        raise ValueError("No readable Factrack titles")
    return sorted(entries.values(), key=lambda entry: (fold(entry.name), entry.key))


def fold(text):
    # The TV keyboard need not support a particular accent or apostrophe.
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if c.isalnum())


EPISODE_QUERY = re.compile(
    r"(?<!\w)(?:s([0-9]{1,5})\s*e([0-9]{1,5})|([0-9]{1,5})x([0-9]{2,5}))\s*$", re.I)


def search(entries, query):
    # Match the numbers as a pair. "S1E1" must not select episode 10.
    # The episode's own title may sit between a show name and its code.
    match = EPISODE_QUERY.search(query)
    if match:
        season, episode, short_s, short_e = match.groups()
        pair = int(season or short_s), int(episode or short_e)
        entries = [e for e in entries if (e.season, e.episode) == pair]
        query = query[:match.start()]
    needle = fold(query)
    if not needle:
        return entries if match else []
    return [e for e in entries if needle in fold(e.name) or needle == fold(e.provider_id)]


def shows(entries):
    groups = defaultdict(list)
    for entry in entries:
        if entry.code:
            groups[entry.provider_id].append(entry)
    result = []
    for items in groups.values():
        items.sort(key=lambda row: (row.season, row.episode))
        # Dist titles are generally "Show: Episode". Keep colons in the show
        # name if they are shared by every episode.
        name = items[0].name.rsplit(": ", 1)[0]
        while ": " in name and not all(i.name.startswith(name + ": ") for i in items):
            name = name.rsplit(": ", 1)[0]
        result.append((name, items))
    return sorted(result, key=lambda pair: fold(pair[0]))


def load(server):
    url = server + "/api/v1/tracks?source=both" if server else client.DIST + "/index.json"
    return parse(client._get_json(url, timeout=8), bool(server))


def timeline(entry, server, level, spoilers):
    """Never silently switch catalogs or show a different cut as the selected source."""
    if level not in ("light", "medium", "heavy"):
        level = "medium"
    if server:
        track = title.server_track(server, entry.key, level, spoilers, timeout=8)
    else:
        bundle = client._get_json(client.DIST + "/" + entry.key + "/bundle.json", timeout=8)
        track = client.compile_track(bundle, level=level, spoilers=spoilers) if bundle else None
    if not isinstance(track, dict) or not isinstance(track.get("notes"), list):
        raise ValueError("Track is unavailable")
    return sorted((n for n in track["notes"] if client.usable(n) and title.safe_text(n["text"]).strip()
                   and (spoilers or n.get("spoiler") is not True)), key=lambda note: note["start_ms"])


def category(note):
    key = note.get("category")
    if isinstance(key, str) and key != "other":
        return client.CATEGORIES.get(key)
    return None


def clock(ms):
    minutes, seconds = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:" if hours else "") + f"{minutes:02}:{seconds:02}"


def library(entries, rpc):
    """Index Kodi's IDs locally. A show in the library does not imply owning all its episodes."""
    movies = {e.provider_id: e.key for e in entries if not e.code}
    episodes = {(e.provider_id, e.season, e.episode): e.key for e in entries if e.code}
    matched = defaultdict(list)
    series = {}

    def rows(kind, properties, **params):
        result = rpc("VideoLibrary.Get" + kind, properties=properties, **params)
        if not isinstance(result, dict) or not isinstance(result.get(kind.lower(), []), list):
            raise ValueError("Kodi library is unavailable")
        return (row for row in result.get(kind.lower(), []) if isinstance(row, dict))

    def imdb(row):
        ids = row.get("uniqueid")
        if not isinstance(ids, dict):
            ids = {}
        return title.imdb_id(ids.get("imdb")) or title.imdb_id(row.get("imdbnumber"))

    def add(key, row, field):
        dbid = row.get(field)
        if key and type(dbid) is int and dbid > 0:
            label = title.safe_text(row.get("label")) or key
            year = row.get("year")
            if field == "movieid" and type(year) is int and 1800 <= year <= 2199:
                if not label.endswith(f"({year})"):
                    label += f" ({year})"
            matched[key].append(({field: dbid}, label))

    if movies:
        for row in rows("Movies", ["uniqueid", "imdbnumber", "year"]):
            add(movies.get(imdb(row)), row, "movieid")
    if episodes:
        wanted = {key[0] for key in episodes}
        for row in rows("TVShows", ["uniqueid", "imdbnumber"]):
            show = row.get("tvshowid")
            if type(show) is int and show > 0 and imdb(row) in wanted:
                series[show] = imdb(row)
        if series:
            # Fetch only the matching show for a detail page. Batch multiple
            # shows into one request when filtering an entire library.
            params = {"tvshowid": next(iter(series))} if len(series) == 1 else {}
            for row in rows("Episodes", ["tvshowid", "season", "episode"], **params):
                if not all(type(row.get(k)) is int for k in ("tvshowid", "season", "episode")):
                    continue
                key = (series.get(row["tvshowid"]), row["season"], row["episode"])
                add(episodes.get(key), row, "episodeid")
    return dict(matched)
