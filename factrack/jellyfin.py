"""Talk to Jellyfin or Emby: sign in, list libraries and titles, read subtitles, refresh items.

The two share most of their API (Jellyfin began as a fork of Emby). The differences that matter here: how a request
says who it is (Jellyfin: the Authorization header; Emby: X-Emby-Authorization and X-Emby-Token), and Quick Connect,
Jellyfin's sign-in with a code, which Emby doesn't have (Emby signs in with a user name and password).
"""

from __future__ import annotations

import logging
import re
import time
from email.utils import parsedate_to_datetime

import httpx

from .media import partial_track
from .plex import MediaItem, PlexBadAnswer, _int, _rows, number, text, token as token_of

log = logging.getLogger("factrack")

KINDS = ("jellyfin", "emby")
PAGE = 500
READS, READ_AGAIN_S = 3, 1  # a list of titles that doesn't add up is read again
VERSIONS_AT_ONCE = 100  # ids in one address
SAVED_AT_ONCE = 100  # titles saved since the last look that are compared one by one
MAX_EPISODES_PER_FILE = 10  # a file said to hold more is taken as its first episode alone (a numbering mistake)
# A file named as the first of several parts (Jellyfin's and Emby's stacking names: cd1, dvd1, part1, pt1, disc1,
# disk1, or part a): its other parts are worth asking for even when the item doesn't say how many there are.
_PART_ONE = re.compile(r"(?:[ ._-]+|(?<=[\])}]))[\[(]?(?:cd|dvd|part|pt|dis[ck])[ ._-]*(?:0*1|a)[\])]?$", re.I)
SUB_CODECS = {"srt": "srt", "subrip": "srt", "ass": "ass", "ssa": "ssa", "vtt": "vtt", "webvtt": "vtt"}


class MediaServerError(httpx.HTTPError):
    """Jellyfin or Emby answered, but not with what they send."""


def _auth_value(device_id: str, token: str | None) -> str:
    # (Jellyfin and Emby list this under Devices: the real version, where it said 0.3 for every release)
    from .logs import version
    shown = re.sub(r"[^0-9A-Za-z.+-]", "", version()) or "dev"
    parts = ['Client="Factrack"', 'Device="Factrack server"', f'DeviceId="{device_id}"', f'Version="{shown}"']
    if token:
        parts.append(f'Token="{token}"')
    return "MediaBrowser " + ", ".join(parts)


def headers(kind: str, device_id: str, token: str | None = None) -> dict:
    h = {"Accept": "application/json"}
    if kind == "emby":
        h["X-Emby-Authorization"] = _auth_value(device_id, None)
        if token:
            h["X-Emby-Token"] = token
    else:
        h["Authorization"] = _auth_value(device_id, token)
    return h


def _json(r: httpx.Response, kind: str):
    try:
        return r.json()
    except (ValueError, RecursionError) as e:
        raise MediaServerError(f"{kind.title()} sent something that isn't {kind.title()} data. Is the address right?") from e


def _same_id(a, b) -> bool:
    return str(a or "").replace("-", "").lower() == str(b or "").replace("-", "").lower()


def _ids(item: dict) -> dict:
    """ProviderIds as Factrack ids: {"imdb": "tt…", "tmdb": 278, "tvdb": 81189}, leaving out anything malformed."""
    raw = item.get("ProviderIds") if isinstance(item.get("ProviderIds"), dict) else {}
    low = {str(k).lower(): str(v).strip() for k, v in raw.items() if v not in (None, "")}
    out: dict = {}
    if re.fullmatch(r"tt[0-9]{1,12}", low.get("imdb", "")):
        out["imdb"] = low["imdb"]
    for k in ("tmdb", "tvdb"):
        n = _int(low.get(k))
        if n and 0 < n < 10 ** 12:
            out[k] = n
    return out


def _poster(item: dict) -> dict:
    """{"poster": the address of a title's main picture}, with its tag, which changes when the picture does."""
    tags = item.get("ImageTags") if isinstance(item.get("ImageTags"), dict) else {}
    tag, iid = tags.get("Primary"), str(item.get("Id") or "")
    if not isinstance(tag, str) or not re.fullmatch(r"[\w-]+", tag) or not re.fullmatch(r"[\w-]+", iid):
        return {}
    return {"poster": f"/Items/{iid}/Images/Primary?tag={tag}"}


def canonical_id(kind: str, value) -> str:
    """Only Jellyfin GUIDs have interchangeable dashed and compact spellings."""
    raw = text(value)
    if kind == "jellyfin" and re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", raw, re.I):
        return raw.replace("-", "").lower()
    return raw


def item_key(kind: str, item_id: str) -> str:
    """The key this server uses for a Jellyfin or Emby title (Plex titles keep Plex's own ratingKey)."""
    return f"{kind}-{canonical_id(kind, item_id)}"


class SessionCopies:
    """What a session plays, among the scanned titles: the title, and which of its versions. Told by the player's
    MediaSourceId, whatever the order in a session. A version (and each later part of a split film) is an item of its
    own there, and some players name that one: Jellyfin then says "Video" for its type and nothing else about it."""

    def __init__(self, kind: str):
        self.kind = kind
        self._index = (None, {})

    def _aliases(self, items: dict) -> dict[str, tuple[str, str, int] | None]:
        """Other ids a title plays under: {id: (the title's id, its version's source id, where it starts in ms)}. Made
        once per snapshot, never by looking through the library at each poll."""
        snapshot, aliases = self._index
        if snapshot is items:
            return aliases
        aliases, tracks = {}, {}
        for item in list(items.values()):
            ids, extra = item.extra.get("source_ids") or [], item.extra
            parent = canonical_id(self.kind, extra.get("id"))
            if not ids or not parent or item.rating_key != item_key(self.kind, parent):
                continue
            found = [(a, ids[slot], 0) for names in (ids, extra.get("source_items") or [])
                     for slot, a in enumerate(names[:len(ids)])]
            lengths, part_ids = extra.get("lengths") or {}, extra.get("part_ids") or {}
            for slot, files in enumerate((extra.get("server_versions") or [])[:len(ids)]):
                start = 0
                for before, path in zip(files, files[1:]):
                    if before not in lengths:
                        break  # where this part begins isn't known: better nothing than facts at the wrong time
                    start += lengths[before]
                    if part_ids.get(path):
                        found.append((canonical_id(self.kind, part_ids[path]), ids[slot], start))
            for alias, source, start in found:
                if not alias or alias == parent:
                    continue
                if alias not in aliases:
                    aliases[alias], tracks[alias] = (parent, source, start), item.track_key
                elif aliases[alias] and aliases[alias][0] != parent and tracks[alias] != item.track_key:
                    aliases[alias] = None  # two different titles say it's theirs
        self._index = (items, aliases)
        return aliases

    def alias(self, items: dict, item_id) -> tuple[str, str, int] | None:
        """(title's id, version's source id, start in ms) for a version or later part played as an item of its own."""
        item_id = canonical_id(self.kind, item_id)
        if not item_id or item_key(self.kind, item_id) in items:
            return None
        return self._aliases(items).get(item_id)

    def resolve(self, items: dict, playing: dict, state: dict) -> tuple[str, int | None]:
        item_id = canonical_id(self.kind, playing.get("Id"))
        source = canonical_id(self.kind, state.get("MediaSourceId"))
        item = items.get(item_key(self.kind, item_id))
        if found := self.alias(items, item_id):
            item_id, own_source, start = found
            item = items.get(item_key(self.kind, item_id))
            source = own_source if start or not source else source
        ids = item.extra.get("source_ids") if item else None
        if not ids or len(ids) < 2:
            return item_id, None
        if source and ids.count(source) == 1:
            return item_id, ids.index(source)
        path = playing.get("Path")
        versions = item.extra.get("server_versions") or []
        matches = [i for i, group in enumerate(versions) if path and path in group]
        return item_id, matches[0] if len(matches) == 1 and not source else None


class MediaServer:
    """One Jellyfin or Emby server, signed in as one user."""

    clock_behind = 0.0  # how many seconds its clock is behind ours, by its last answer

    def __init__(self, kind: str, url: str, token: str = "", user_id: str = "", device_id: str = "factrack",
                 transport: httpx.BaseTransport | None = None, verify: bool = False):
        if kind not in KINDS:
            raise ValueError(kind)
        self.kind, self.url, self.user_id, self.device_id = kind, url.rstrip("/"), user_id, device_id
        self.client = httpx.Client(base_url=self.url, headers=headers(kind, device_id, token or None), timeout=30,
                                   transport=transport, verify=verify)

    @property
    def name(self) -> str:
        return "Emby" if self.kind == "emby" else "Jellyfin"

    def _req(self, method: str, path: str, **kw):
        r = self.client.request(method, path, **kw)
        try:
            self.clock_behind = time.time() - parsedate_to_datetime(r.headers["date"]).timestamp()
        except (KeyError, TypeError, ValueError, OverflowError):
            self.clock_behind = 0.0
        r.raise_for_status()
        return _json(r, self.kind) if r.content else None

    def _get(self, path: str, **params):
        return self._req("GET", path, params=params)

    # ---- who it is ----
    def public_info(self) -> dict:
        """No sign-in needed: name, version, and which product answered."""
        body = self._get("/System/Info/Public")
        if not isinstance(body, dict) or not body.get("Id"):
            raise MediaServerError(f"That address didn't answer like a {self.name} server.")
        product = str(body.get("ProductName") or "")
        return {"name": text(body.get("ServerName")) or self.name, "version": text(body.get("Version")) or None,
                "id": text(body["Id"]), "product": "jellyfin" if "jellyfin" in product.lower() else "emby"}

    def identity(self) -> dict:
        info = self.public_info()
        return {"name": info["name"], "version": info["version"]}

    # ---- signing in ----
    def quick_connect_start(self) -> dict:
        """Jellyfin only: a code the person types in any signed-in Jellyfin app (Settings > Quick Connect)."""
        body = self._req("POST", "/QuickConnect/Initiate")
        if not isinstance(body, dict) or not text(body.get("Secret")) or not text(body.get("Code")):
            raise MediaServerError("Quick Connect is turned off on this Jellyfin server. Turn it on in Dashboard > "
                                   "General, or sign in with a user name and password.")
        return {"secret": text(body["Secret"]), "code": text(body["Code"])}

    def quick_connect_done(self, secret: str) -> bool:
        body = self._get("/QuickConnect/Connect", Secret=secret)
        return isinstance(body, dict) and bool(body.get("Authenticated"))

    def quick_connect_finish(self, secret: str) -> dict:
        return self._signed_in(self._req("POST", "/Users/AuthenticateWithQuickConnect", json={"Secret": secret}))

    def sign_in(self, username: str, password: str) -> dict:
        return self._signed_in(self._req("POST", "/Users/AuthenticateByName", json={"Username": username, "Pw": password}))

    def _signed_in(self, body) -> dict:
        user = body.get("User") if isinstance(body, dict) else None
        if not isinstance(user, dict) or not token_of(body.get("AccessToken")) or not text(user.get("Id")):
            raise MediaServerError(f"{self.name} didn't sign in. Check the user name and password.")
        return {"token": token_of(body["AccessToken"]), "user_id": text(user["Id"]), "user": text(user.get("Name"))}

    # ---- libraries and titles ----
    def libraries(self) -> list[dict]:
        views = self._get(f"/Users/{self.user_id}/Views")
        rows = views.get("Items") if isinstance(views, dict) else None
        if not isinstance(rows, list):
            raise MediaServerError(f"{self.name} sent something unexpected for its libraries.")
        try:  # where each library's folders are (admins only): used to suggest folder mappings
            folders = self._get("/Library/VirtualFolders")
        except httpx.HTTPError:
            folders = []
        where = {canonical_id(self.kind, f.get("ItemId")): [p for p in f["Locations"] if isinstance(p, str)]
                 for f in folders if isinstance(f, dict) and isinstance(f.get("Locations"), list)
                 } if isinstance(folders, list) else {}
        out = []
        for v in rows:
            if not isinstance(v, dict) or not v.get("Id"):
                continue
            ctype = str(v.get("CollectionType") or "").lower()
            if ctype not in ("movies", "tvshows", "mixed", "homevideos", ""):
                continue
            out.append({"key": str(v["Id"]), "title": text(v.get("Name")) or "Library",
                        "type": "show" if ctype == "tvshows" else "movie" if ctype == "movies" else "mixed",
                        "locations": where.get(canonical_id(self.kind, v["Id"]), [])})
        return out

    def _all(self, make=list, **params) -> list:
        """Every title of one kind in a library. A read that doesn't add up is made again: titles shift between pages
        while the server is still adding them. The same titles twice means its count is wrong, not the list. Real
        servers do that for good (jellyfin/jellyfin#15186: 1,074 counted, 1,071 listed), and refusing those would leave
        the library without any facts. A list with half of it missing is refused: the one read before stays.
        make(rows): what to keep of each, a page at a time. A title is up to 10 KB as sent, and 30,000 of those were
        more than a small NAS has memory for."""
        found, before = {}, None
        for again in range(READS):
            if again:
                time.sleep(READ_AGAIN_S)
            got, said = self._read_all(params, make)
            found.update(got)
            if len(got) >= said:
                return list(got.values())
            if got.keys() == before:
                break
            before = got.keys()
        if len(found) * 2 <= said:
            raise MediaServerError(f"{self.name} listed only {len(found)} of {said} titles. Try a fresh scan.")
        log.info("%s counts %d titles in a library and lists %d: going on with those", self.name, said, len(found))
        return list(found.values())

    def _read_all(self, params: dict, make) -> tuple[dict, int]:
        """(the titles by id, how many there should be)"""
        found, start, said = {}, 0, 0
        while True:
            body = self._get(f"/Users/{self.user_id}/Items", StartIndex=start, Limit=PAGE, Recursive="true",
                             EnableImages="true", EnableImageTypes="Primary", ImageTypeLimit=1, EnableUserData="false",
                             **params)
            rows = body.get("Items") if isinstance(body, dict) else None
            if not isinstance(rows, list):
                raise MediaServerError(f"{self.name} sent something unexpected for a library's titles.")
            new = {}
            for r in rows:
                if isinstance(r, dict) and text(r.get("Id")).strip() and (i := canonical_id(self.kind, r["Id"])) not in found:
                    new.setdefault(i, r)
            found.update(zip(new, make(new.values())))
            total = _int(body.get("TotalRecordCount"))
            if total is not None:
                said = max(said, total)
            if not new:  # the end, or a server that sends the same page whatever is asked for
                return found, max(said, start)
            start += len(rows)
            if start >= said if said else len(rows) < PAGE:  # (some omit totals: a full page may have a successor)
                return found, max(said, start)

    def saved_since(self, when: float) -> set[str]:
        """Ids of the films and episodes this server has saved since then, newest first and no more than a hundred.
        (Jellyfin also saves titles again that nothing happened to.) `when` is by our clock and the server answers by
        its own: one five minutes behind never seemed to have saved anything, so then it's asked again by that one."""
        out = self._saved_since(when)
        return out | self._saved_since(when - self.clock_behind) if self.clock_behind > 60 else out

    def _fields(self) -> str:
        """Emby gives a title's year, its other versions and its number of parts in a list only when asked: without
        AlternateMediaSources a film kept in 4K and 1080p looked like one file, and the other never got facts."""
        return "ProviderIds,Path,MediaSources" + (
            ",ProductionYear,AlternateMediaSources,PartCount" if self.kind == "emby" else "")

    @staticmethod
    def _version_files(it: dict) -> list[str]:
        """The first file of each version of a title (the later parts of a split film aren't in a list)."""
        files = list(dict.fromkeys(m["Path"] for m in _rows(it, "MediaSources")
                                   if isinstance(m.get("Path"), str) and m["Path"]))
        return files or ([it["Path"]] if isinstance(it.get("Path"), str) else [])

    def saved_versions(self, when: float) -> dict[str, list[str]] | None:
        """The titles this server has saved since then, each with the files of its versions. None when there are too
        many to look at one by one: it has gone through a whole library (Jellyfin then saves every title again)."""
        body = self._get("/Items", Recursive="true", IncludeItemTypes="Movie,Episode", Fields=self._fields(),
                         StartIndex=0, Limit=SAVED_AT_ONCE, EnableTotalRecordCount="false", EnableImages="false",
                         EnableUserData="false", **({"UserId": self.user_id} if self.user_id else {}),
                         MinDateLastSaved=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(
                             when - (self.clock_behind if self.clock_behind > 60 else 0))))
        rows = [r for r in _rows(body, "Items") if r.get("Id")]
        if len(rows) >= SAVED_AT_ONCE:
            return None
        self._links_kept(rows)
        return {str(r["Id"]): self._version_files(r) for r in rows}

    def _saved_since(self, when: float) -> set[str]:
        body = self._get("/Items", Recursive="true", IncludeItemTypes="Movie,Episode", SortBy="DateCreated",
                         SortOrder="Descending", Limit="100", EnableTotalRecordCount="false", EnableImages="false",
                         EnableUserData="false", **({"UserId": self.user_id} if self.user_id else {}),
                         MinDateLastSaved=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when)))
        return {str(it["Id"]) for it in _rows(body, "Items") if it.get("Id")}

    def sample_files(self, library: dict) -> list[str]:
        """A few of a library's files, to find its folder by."""
        body = self._get(f"/Users/{self.user_id}/Items", ParentId=library["key"], IncludeItemTypes="Movie,Episode",
                         Fields="Path", StartIndex=0, Limit=5, Recursive="true")
        return [r["Path"] for r in _rows(body, "Items") if isinstance(r.get("Path"), str)]

    def items(self, library: dict) -> list[MediaItem]:
        lib = library["key"]
        shows = {canonical_id(self.kind, s["Id"]): (text(s.get("Name")), _ids(s), _poster(s))
                 for s in self._all(ParentId=lib, IncludeItemTypes="Series", Fields="ProviderIds")}
        titles = self._all(lambda rows: self._titles(list(rows), shows), ParentId=lib, IncludeItemTypes="Movie,Episode",
                           Fields=self._fields())
        return [t for of_one in titles for t in of_one]

    def _titles(self, rows: list[dict], shows: dict) -> list[list[MediaItem]]:
        """What each row is here: one title, or one for each episode its file holds."""
        self._links_kept(rows)
        made = []
        for it in rows:
            out = []
            made.append(out)
            sources, files = _rows(it, "MediaSources"), self._version_files(it)
            ids = _ids(it)
            extra = {"id": str(it["Id"]), **self._parts(it, files)}
            if len(sources) > 1 or extra.get("parts"):
                # Keep the original version slots, even for a copy with no
                # visible file. A split movie still occupies only one slot.
                stacks = {group[0]: group for group in extra.get("parts", [])}
                extra["source_ids"] = [canonical_id(self.kind, m.get("Id")) for m in sources]
                if self.kind == "emby":  # (Jellyfin's version ids are its items' ids; Emby's are "mediasource_21")
                    extra["source_items"] = [text(m.get("ItemId")) for m in sources]
                extra["server_versions"] = [stacks.get(p, [p]) if isinstance(p, str) and p else []
                                            for p in (m.get("Path") for m in sources)]
                if not sources and files:
                    extra["server_versions"] = [stacks.get(files[0], [files[0]])]
            for stack in extra.get("parts") or []:
                files = files + [f for f in stack if f not in files]
            common = dict(rating_key=item_key(self.kind, str(it["Id"])), title=text(it.get("Name")),
                          year=_int(it.get("ProductionYear")), files=files, imdb=ids.get("imdb"), tmdb=ids.get("tmdb"),
                          source=self.kind)
            if it.get("Type") == "Episode":
                show_title, show_ids, poster = shows.get(canonical_id(self.kind, it.get("SeriesId")), (text(it.get("SeriesName")), {}, {}))
                extra.update(poster)
                first, last = number(it.get("IndexNumber")), number(it.get("IndexNumberEnd"))
                # One file holding several episodes (S01E01-E02) is one item here, numbered first to last. Plex lists
                # each episode of such a file on its own, and so does Factrack: each has its own notes, and the
                # file gets all of them in order.
                numbers = list(range(first, last + 1)) if first is not None and last is not None and \
                    first < last <= first + MAX_EPISODES_PER_FILE - 1 else [first]
                for n in numbers:
                    key = common["rating_key"] if n == first else f"{common['rating_key']}-e{n}"
                    out.append(MediaItem(kind="episode", show_title=show_title or None, show_imdb=show_ids.get("imdb"),
                                         show_tmdb=show_ids.get("tmdb"), show_tvdb=show_ids.get("tvdb"),
                                         season=number(it.get("ParentIndexNumber")), episode=n,
                                         **dict(common, rating_key=key, extra=dict(extra))))
            elif it.get("Type") == "Movie":
                out.append(MediaItem(kind="movie", extra={**extra, **_poster(it)}, **common))
        return made

    def _links_kept(self, rows: list[dict]) -> None:
        """Each version's path as it is in the library. Where a video there is a link to a file somewhere else,
        Jellyfin 10.11 gives the file it leads to as the version's path, but looks for subtitle files beside the
        link: written beside the other file, the facts never showed up."""
        if self.kind != "jellyfin":
            return
        others = {}
        for it in rows:
            srcs = [m for m in _rows(it, "MediaSources") if isinstance(m.get("Path"), str)]
            for src in srcs:
                if len(srcs) == 1 or _same_id(src.get("Id"), it.get("Id")):
                    if isinstance(it.get("Path"), str) and it["Path"]:
                        src["Path"] = it["Path"]
                elif src.get("Id"):  # another version is an item of its own, and only that says where it is
                    others.setdefault(canonical_id(self.kind, src["Id"]), []).append(src)
        ids = list(others)
        for at in range(0, len(ids), VERSIONS_AT_ONCE):
            try:
                body = self._get(f"/Users/{self.user_id}/Items", Ids=",".join(ids[at:at + VERSIONS_AT_ONCE]), Fields="Path")
            except (httpx.HTTPError, MediaServerError, ValueError):
                return  # as given: right for every video that isn't a link
            found = body.get("Items") if isinstance(body, dict) else None
            for v in found if isinstance(found, list) else []:
                if isinstance(v, dict) and isinstance(v.get("Path"), str) and v["Path"]:
                    for src in others.get(canonical_id(self.kind, v.get("Id")), []):
                        src["Path"] = v["Path"]

    def _parts(self, it: dict, files: list[str]) -> dict:
        """Films (or episodes) split into several files ("Movie - cd1.mkv", "cd2"): Jellyfin and Emby list only each
        version's first file, and its other files as that version's additional parts. {"parts": each split version's
        paths in order, "part_ids": each later part's own item id (its subtitles are its own), "lengths": each
        file's running time in ms}, or {} when nothing is split."""
        count = _int(it.get("PartCount")) or 0
        srcs = [m for m in _rows(it, "MediaSources") if isinstance(m.get("Path"), str)]
        if not srcs and files:
            srcs = [{"Id": it.get("Id"), "Path": files[0]}]
        stacks, ids, lengths = [], {}, {}
        for src in srcs:
            first = src["Path"]
            if _int(src.get("RunTimeTicks")):
                lengths[first] = _int(src["RunTimeTicks"]) // 10_000
            # The title's own file (sources may be sorted best first), or another version, an item of its own
            own = first == it.get("Path") or len(srcs) == 1 or \
                _same_id(src.get("Id"), it["Id"])
            named = _PART_ONE.search(first.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0])
            if not named and not (own and count > 1):
                continue
            try:
                # (Emby leaves out where each part is unless asked: a film's second file never got its facts)
                body = self._get(f"/Videos/{it['Id'] if own else src.get('ItemId') or src.get('Id')}/AdditionalParts",
                                 userId=self.user_id, Fields="Path,MediaSources")
            except (httpx.HTTPError, ValueError):
                continue
            rows = body.get("Items") if isinstance(body, dict) else None
            stack = [first]
            for r in rows if isinstance(rows, list) else []:
                if not isinstance(r, dict):
                    continue
                part_srcs = _rows(r, "MediaSources")
                path = r.get("Path") if isinstance(r.get("Path"), str) else next(
                    (m["Path"] for m in part_srcs if isinstance(m.get("Path"), str)), None)
                if not path or path in stack or path in files:
                    continue
                stack.append(path)
                if r.get("Id"):
                    ids[path] = str(r["Id"])
                ticks = _int(r.get("RunTimeTicks")) or next((_int(m.get("RunTimeTicks")) for m in part_srcs
                                                             if m.get("Path") == path), None)
                if ticks:
                    lengths[path] = ticks // 10_000
            if len(stack) > 1:
                stacks.append(stack)
        if not stacks:
            return {}
        return {"parts": stacks, "part_ids": ids, "lengths": lengths}

    def item(self, item_id: str) -> dict:
        body = self._get(f"/Users/{self.user_id}/Items/{item_id}", Fields=self._fields())
        if not isinstance(body, dict):
            return {}
        self._links_kept([body])
        return body

    def subtitle_streams(self, meta: dict, file: str | None = None) -> list[dict]:
        """English text subtitles the server has for a file (its downloads and sidecars it indexed), best first.
        Embedded ones are read from the file itself with ffprobe instead; Factrack's own (zxx, mis) never count."""
        out = []
        for src in _rows(meta, "MediaSources"):
            if file and src.get("Path") != file:
                continue
            for s in _rows(src, "MediaStreams"):
                if s.get("Type") != "Subtitle" or not s.get("IsExternal"):
                    continue
                codec = str(s.get("Codec") or "").lower()
                lang = str(s.get("Language") or "").lower()
                # The display label and the filename can say "forced" or
                # "commentary" even when Title says only "English".
                filename = text(s.get("Path")).replace("\\", "/").rsplit("/", 1)[-1]
                labels = (text(s.get("Title")), text(s.get("DisplayTitle")), filename)
                own = f"{text(meta.get('Name'))} {text(meta.get('SeriesName'))} {text(src.get('Path'))}"
                index = s.get("Index")
                if (codec not in SUB_CODECS or s.get("IsForced") or s.get("IsCommentary")
                        or any(partial_track(label, own) or re.search(r"\bfactrack\b", label, re.I) for label in labels)
                        or re.split("[-_]", lang)[0] not in ("en", "eng")
                        or not src.get("Id") or not meta.get("Id")
                        or type(index) not in (int, str) or not re.fullmatch("[0-9]+", str(index))):
                    continue
                out.append({"id": f"{src['Id']}-{index}", "ext": "srt", "lang": lang,
                            "title": text(s.get("DisplayTitle")) or text(s.get("Title")),
                            "revision": (text(s.get("Path")), text(src.get("ETag")), codec, labels[:2]),
                            "key": f"/Videos/{meta['Id']}/{src['Id']}/Subtitles/{index}/Stream.srt"})
        return out

    def download(self, path: str) -> bytes:
        r = self.client.get(path)
        r.raise_for_status()
        return r.content

    def refresh(self, item_id: str) -> None:
        """Ask the server to look at the title's folder again, so it finds the new subtitle files."""
        params = {"Recursive": "false", "MetadataRefreshMode": "Default", "ReplaceAllMetadata": "false"}
        if self.kind == "jellyfin":  # (Emby has no "None" here and answers 400: the new files stayed unseen for hours)
            params["ImageRefreshMode"] = "None"
        self.client.post(f"/Items/{item_id}/Refresh", params=params).raise_for_status()


__all__ = ["MediaServer", "MediaServerError", "KINDS", "headers", "item_key", "PlexBadAnswer"]
