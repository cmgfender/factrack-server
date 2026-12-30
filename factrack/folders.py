"""Plain folders of video files: find the videos, and work out which movie or episode each one is (SPEC Appendix D).

No media server needed. The files are read where they are (folders mounted into the container, such as /media on
Unraid), and the trivia subtitle files are written next to them, where Infuse, VLC, Kodi and every other player find
them. A title the name and .nfo files can't settle is looked up by name (lookup.py) in the background, and the
owner can always correct a match on its title page.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import os
import re
import time
from pathlib import Path

from . import client as fk
from . import lookup as lookup_mod
from .media import _PART, stacked
from .plex import MediaItem

log = logging.getLogger("factrack")

VIDEO = {"." + e for e in fk.VIDEO_EXTENSIONS}
SKIP_DIRS = {"extras", "featurettes", "behind the scenes", "deleted scenes", "trailers", "samples", "sample",
             "interviews", "scenes", "shorts", "other", "clips", "backdrops", "theme-music",
             "plex versions",  # Plex's own optimized copies
             "@eadir", "#recycle", "#snapshot", "$recycle.bin", "lost+found", ".trash", ".trashes"}
DISC_DIRS = {"video_ts", "bdmv"}  # the pieces of a DVD or Blu-ray, not titles (SPEC Appendix D)
SAMPLE = re.compile(r"(^|[ ._-])sample\d*$", re.I)
# An extra kept beside its film or episode, named as Plex, Jellyfin, Emby and Kodi read them: "Heat (1995)-trailer.mkv",
# "-deleted2", "Heat (1995) trailer.mkv", or "trailer.mkv" alone in the film's folder (SPEC Appendix D). Not a title:
# taken for another copy of the film, it got the film's notes in a subtitle file beside the trailer.
EXTRA = re.compile(r"(?:-(?:behindthescenes|deleted|deletedscene|featurette|interview|scene|short|trailer|other|clip|"
                   r"extra)|(?:^|[ ._])trailer)\d*$", re.I)
MAX_FILES = 100_000  # a mount of a whole disk shouldn't freeze the server


def file_id(path: str | Path) -> str:
    """A short, stable id for a file, from its full path (so a renamed file is a new title)."""
    return hashlib.sha1(str(path).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def item_key(fid: str) -> str:
    return f"file-{fid}"


def tail(path) -> str:
    """A file's folder and name, whatever the program calls the folders above (its container has its own paths)."""
    parts = re.split(r"[/\\]+", path) if isinstance(path, str) else []
    return "/".join(parts[-2:]).casefold()


def told(payload: dict) -> dict[str, dict]:
    """What a Radarr or Sonarr webhook says about the files it names: {tail(path): {"kind", "ids", "title", ...}}, with
    no ids when it gave none. They know exactly which title a file is; their usual folder names ("Skyfall (2012)")
    don't say, and looking that up by name can find two films, or nobody answering."""
    def number(v) -> int | None:
        return v if type(v) is int and v > 0 else None

    def files(*fields) -> list[dict]:
        rows = [r for f in fields for r in (payload[f] if isinstance(payload.get(f), list) else [payload.get(f)])]
        return [r for r in rows if isinstance(r, dict) and tail(r.get("path"))]
    film, show = payload.get("movie"), payload.get("series")
    movies, episodes = files("movieFile", "renamedMovieFiles"), files("episodeFile", "episodeFiles", "renamedEpisodeFiles")
    about, rows = (film, movies) if movies else (show, episodes)
    about = about if isinstance(about, dict) else {}
    ids: dict = {}
    if isinstance(about.get("imdbId"), str) and re.fullmatch(r"tt\d{7,9}", about["imdbId"]):
        ids["imdb"] = about["imdbId"]
    for field in ("tmdb",) if movies else ("tmdb", "tvdb"):
        if number(about.get(f"{field}Id")):
            ids[field] = about[f"{field}Id"]
    hit = {"kind": "movie" if movies else "episode", "ids": ids, "year": number(about.get("year")),
           "title": about["title"][:300] if isinstance(about.get("title"), str) else None}
    if not movies:
        hit["folder"] = tail(about.get("path")).rpartition("/")[2]
        listed = payload.get("episodes")
        numbers = [(e.get("seasonNumber"), e.get("episodeNumber")) for e in listed if isinstance(e, dict)] if isinstance(
            listed, list) else []
        if (numbers and len({tail(r["path"]) for r in rows}) == 1
                and all(type(s) is int and s >= 0 and number(e) for s, e in numbers) and len({s for s, _ in numbers}) == 1):
            hit |= {"season": numbers[0][0], "episode": min(e for _, e in numbers)}
    return {tail(r["path"]): dict(hit, path=r["path"]) for r in rows}


def _reported_videos(videos, told: dict[str, dict]):
    """Find a unique path suffix across container roots. Index once for a whole season import."""
    wanted = {tail(name) for name in told}
    index: dict[tuple, str | Path | None] = {}
    depth = 0
    for video in videos:
        if tail(str(video)) not in wanted:
            continue
        parts = tuple(p.casefold() for p in re.split(r"[/\\]+", str(video)) if p)
        depth = max(depth, len(parts))
        for size in range(2, len(parts) + 1):
            suffix = parts[-size:]
            index[suffix] = video if suffix not in index else None

    for name, hit in told.items():
        parts = tuple(p.casefold() for p in re.split(r"[/\\]+", hit.get("path") or name) if p)
        minimum = 2
        # Season 01/S01E01.mkv may be unique only because the intended show
        # hasn't reached the disk yet. Require the named series folder too.
        folder = hit.get("folder")
        if folder and folder in parts[:-1]:
            minimum = 2 + parts[-2::-1].index(folder)
        elif len(parts) >= 3 and re.fullmatch(r"season[ ._-]*[0-9]+|specials", parts[-2]):
            minimum = 3  # Bazarr only sends a path. Don't wake another series while this one is absent.
        for size in range(min(depth, len(parts)), minimum - 1, -1):
            suffix = parts[-size:]
            if suffix in index:
                if index[suffix] is not None:
                    yield index[suffix], name
                break


def reported_files(items, names: dict | set) -> dict[str, set[str]]:
    """Map exact library paths to the webhook paths they satisfy, across container roots."""
    told = names if isinstance(names, dict) else {name: {} for name in names}
    if not told:
        return {}
    videos = dict.fromkeys(f for item in items for f in item.files)
    matched: dict[str, set[str]] = {}
    for video, name in _reported_videos(videos, told):
        matched.setdefault(video, set()).add(name)
    return matched


def _learn(found_videos: list[Path], told: dict[str, dict], looked_up: dict, root_of: dict) -> dict[str, dict]:
    """Put what Radarr and Sonarr said with the files it is about: {path: lookup}, only what's new. A show's ids go
    for every episode in its folder."""
    def add(video: Path, hit: dict, **more) -> None:
        entry = {"kind": hit["kind"], "ids": hit["ids"], "title": hit["title"], "year": hit["year"], "by": "arr", **more}
        was = looked_up.get(str(video))
        if not isinstance(was, dict) or {k: was.get(k) for k in entry} != entry:
            learned[str(video)] = {**entry, "at": time.time(), "v": lookup_mod.VERSION}
    learned: dict[str, dict] = {}
    shows: dict[Path, dict] = {}
    named = set()
    for video, name in _reported_videos(found_videos, told):
        hit = told[name]
        if not hit.get("ids"):
            continue
        named.add(video)
        add(video, hit, **{k: hit[k] for k in ("season", "episode") if k in hit})
        if hit["kind"] == "episode" and hit["folder"]:
            home = next((p for p in video.parents if p.name.casefold() == hit["folder"]), None)
            if home is not None and str(home) != str(Path(root_of[video])):
                shows[home] = hit
    for video in found_videos if shows else ():
        home = next((p for p in video.parents if p in shows), None)
        if home is None or video in named or (looked_up.get(str(video)) or {}).get("by") == "arr":
            continue
        own = identify(video, root_of[video])
        if own["key"] is None and own["kind"] == "episode":
            add(video, shows[home])
    return learned


def videos(roots: list[str], extras: list[Path] | None = None, strays: list[Path] | None = None,
           codes: tuple[str, ...] = (), listed: dict[str, set[str]] | None = None) -> list[Path]:
    """Every video file under the folders, in a stable order. Hidden files and folders, extras and samples are not
    titles (SPEC Appendix D); the extras beside a title (Heat (1995)-trailer.mkv) go in `extras`, if given. Doesn't
    follow links to folders, so a loop can't trap it. Subtitle files in one of `codes` (Film.zxx.srt) with no video
    of that name beside them go in `strays`, if given: whose they are is for the caller to say. The .nfo files of each
    folder read go in `listed`, if given (see nfo_for)."""
    out: list[Path] = []
    bad: list[str] = []
    discs: list[str] = []
    ends = [f".{c}.srt" for c in codes]
    for root in roots:
        base = Path(root)
        if not base.is_dir():
            log.warning("Media folder %s isn't there (is it mounted into the container?)", root)
            continue
        for dirpath, dirnames, filenames in os.walk(base, onerror=lambda e: log.warning("Can't read %s", e.filename)):
            if listed is not None:
                listed[dirpath] = {f.lower() for f in filenames if f[-4:].lower() == ".nfo"}
            discs += [_shown(dirpath) for d in dirnames if d.lower() in DISC_DIRS]
            dirnames[:] = sorted(d for d in dirnames
                                 if not d.startswith(".") and d.lower() not in SKIP_DIRS | DISC_DIRS)
            if strays is not None and codes:
                stems = {os.path.splitext(f)[0] for f in filenames if os.path.splitext(f)[1].lower() in VIDEO}
                for f in filenames:
                    # (a code can have a track name before it, "Film.Factrack.zxx.srt": the video is Film, and taken
                    # for "Film.Factrack" its facts were cleared)
                    beside = [f[:-len(end)] for end in ends if f.endswith(end)]
                    if beside and not f.startswith(".") and stems.isdisjoint(beside):
                        strays.append(Path(dirpath) / f)
            for f in sorted(filenames):
                p = Path(dirpath) / f
                if f.startswith(".") or p.suffix.lower() not in VIDEO or SAMPLE.search(p.stem):
                    continue
                if EXTRA.search(p.stem):
                    if extras is not None:
                        extras.append(p)
                    continue
                if not _text_ok(str(p)):  # bytes that aren't UTF-8 (an old copy tool): every page showing it failed
                    bad.append(_shown(str(p)))
                    continue
                out.append(p)
                if len(out) >= MAX_FILES:
                    log.warning("Stopped at %d video files; pick narrower media folders", MAX_FILES)
                    return out
    if discs:
        log.warning("Left out %d DVD or Blu-ray folder%s (VIDEO_TS or BDMV): players can't show subtitle files with "
                    "them, so they get no notes. A single video file such as an MKV does: %s", len(discs),
                    "" if len(discs) == 1 else "s", "; ".join(sorted(set(discs))[:5]))
    if bad:
        log.warning("Left out %d video file%s whose name isn't readable text (often from an old copy tool); rename "
                    "%s to get facts for %s: %s", len(bad), "" if len(bad) == 1 else "s",
                    "it" if len(bad) == 1 else "them", "it" if len(bad) == 1 else "them", "; ".join(bad[:5]))
    return out


def _text_ok(s: str) -> bool:
    try:
        s.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _shown(s: str) -> str:
    return s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _read_small(p: Path, limit: int = 256 * 1024) -> str | None:
    try:
        if p.is_file() and p.stat().st_size <= limit:
            return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    return None


def nfo_for(video: Path, listed: dict[str, set[str]] | None = None) -> tuple[str | None, str | None]:
    """The .nfo beside the video (or movie.nfo in its folder), and tvshow.nfo in the show's folder. With `listed` (the
    .nfo files in each folder, from videos()), a file it doesn't have isn't asked for: four questions a title that
    were nearly always "no", each one a trip over a network share."""
    def read(p: Path) -> str | None:
        there = (listed or {}).get(str(p.parent))
        if there is not None and p.name.lower() not in there and p.name.isascii():
            return None
        return _read_small(p)
    nfo = read(video.with_suffix(".nfo")) or read(video.parent / "movie.nfo")
    show = read(video.parent / "tvshow.nfo") or read(video.parent.parent / "tvshow.nfo")
    return nfo, show


def _episode_title(stem: str) -> str:
    """'Breaking Bad - S01E02 - Cat's in the Bag' -> "Cat's in the Bag"."""
    m = fk._SXXEXX.search(stem) or fk._NXNN.search(stem)
    if not m:
        # A show named by date or by a number alone (SPEC Appendix D): "2024-03-05 · A Guest", "Enter Naruto".
        # Only for a file identify() took as an episode, so the same marker is found here.
        dated = fk._DATED.search(stem)
        m = dated or fk._NUMBERED.search(stem)
        if not m:
            return ""
        rest = fk._clean_name(stem[m.end():])
        r = fk._RELEASE.search(rest)
        rest = fk._tidy(rest[:r.start()] if r else rest)
        if not dated:
            return rest
        day = re.sub(r"[ ._]", "-", dated.group(0))
        return f"{day} · {rest}" if rest else day
    rest = re.sub(r"^(?:[ ._+&-]{0,3}(?:s\d{1,3}[ ._-]?e|\d{1,2}x(?=\d{2})|e)\d{1,4}(?![a-df-z0-9]))+", "", stem[m.end():],
                  flags=re.I)  # S01E01E02, S01E01-S01E02
    if (last_episode(stem, int(m.group(2))) or 0) > int(m.group(2)):
        rest = re.sub(r"^(?:-\d{1,3}(?!\d))+", "", rest)  # S01E01-02
    rest = fk._clean_name(rest)
    r = fk._RELEASE.search(rest)
    return fk._tidy(rest[:r.start()] if r else rest)


MAX_EPISODES_PER_FILE = 10  # a name that seems to hold more is taken as its first episode alone
_MORE_EPISODES = re.compile(r"[ ._-]{0,3}e(\d{1,4})|-(\d{1,3})(?![\dp])| ?(?:\+ ?e?|& ?e)(\d{1,4})(?![\dp])", re.I)
_SAME_SEASON = re.compile(r"([ ._-]{0,3}|(?: ?[+&] ?))(?:s(\d{1,3})(?=[ ._-]?e\d)|(\d{1,2})x(?=\d{2,3}(?![a-z0-9])))", re.I)


def last_episode(stem: str, first: int | None) -> int | None:
    """The last episode a file holds, from its name: S01E01-E02, S01E01E02, S01E01-02, S01E01.S01E02 (one of Sonarr's
    ways) and 1x01-1x02 hold episodes 1 and 2 (identify() matches such a file to its first episode, SPEC Appendix D).
    `first` is the file's first one: with another than its name says (it was matched by hand, to episode 5), it still
    holds as many (5 and 6)."""
    m = fk._SXXEXX.search(stem) or fk._NXNN.search(stem)
    if first is None or not m:
        return first
    named = int(m.group(2))
    last, rest = named, stem[m.end():]
    while True:
        again = _SAME_SEASON.match(rest)  # "-S01E02": the season said again (another one isn't in this file)
        if again and int(again.group(2) or again.group(3)) == int(m.group(1)):
            rest = "e" + re.sub(r"^[ ._-]?e", "", rest[again.end():], flags=re.I)
        elif m.re is fk._NXNN:
            break  # (1x01-02: as likely a name that starts with a number)
        if not (more := _MORE_EPISODES.match(rest)):
            break
        n = int(more.group(1) or more.group(2) or more.group(3))
        if not last < n < named + MAX_EPISODES_PER_FILE:
            break
        last, rest = n, rest[more.end():]
    return first + last - named


_FOLDER_TAGS = re.compile(r"\{[^}]*\}|\[[^\]]*\]|\((?:19|20)\d\d\)")


def _as_its_folder_spells(video: Path, title: str) -> str:
    """A show's name the way its folder spells it, when the folder and the file say the same name: files named
    `marvels.agents.of.s.h.i.e.l.d.s01e01.mkv` in `Marvel's Agents of S.H.I.E.L.D/Season 1` listed the show as
    "marvels agents of s h i e l d", and one differently spelled file made a second show in the library."""
    def plain(text: str) -> str:
        return "".join(c for c in text.casefold() if c.isalnum())
    for folder in (video.parent, video.parent.parent):
        name = " ".join(_FOLDER_TAGS.sub(" ", folder.name).split())
        if name and name != title and plain(name) == plain(title) and not fk._SEASON_DIR.fullmatch(name):
            return name
    return title


def to_item(video: Path, found: dict, root: str = "", episode: int | None = None) -> MediaItem:
    """A file as a library title, from what identify() (or a lookup, or the owner) said it is. `episode`: another
    episode the same file holds (S01E01-E02), as a title of its own, as Plex lists it."""
    ids = found.get("ids") or {}
    key = item_key(file_id(video)) + (f"-e{episode}" if episode is not None else "")
    common = dict(rating_key=key, files=[str(video)], source="files",
                  extra={"path": str(video), "by": found.get("by"), "root": root})
    if found.get("kind") == "episode":
        number = episode if episode is not None else found.get("episode")
        # (a file with no episode name in it: "Episode 9", as Plex calls it. The file's name said the show and
        # the numbers twice: "Breaking Bad S01E01 · Breaking Bad - S01E01")
        return MediaItem(kind="episode", title=_episode_title(video.stem) or (
                             f"Episode {number}" if number is not None else video.stem), year=None,
                         show_title=found.get("shown") or found.get("title") or video.parent.name, show_imdb=ids.get("imdb"),
                         show_tmdb=ids.get("tmdb"), show_tvdb=ids.get("tvdb"), season=found.get("season"),
                         episode=episode if episode is not None else found.get("episode"), **common)
    return MediaItem(kind="movie", title=found.get("title") or video.stem, year=found.get("year"),
                     imdb=ids.get("imdb"), tmdb=ids.get("tmdb"), **common)


def from_key(key: str | None) -> dict:
    """Ids and numbers from a title path someone picked: movies/tt…, movies/tmdb-…, tv/{show}/s01e02."""
    m = re.fullmatch(r"movies/(tt\d{7,9}|tmdb-(\d+))", key or "")
    if m:
        return {"kind": "movie", "ids": {"tmdb": int(m.group(2))} if m.group(2) else {"imdb": m.group(1)}}
    m = re.fullmatch(r"tv/(tt\d{7,9}|tmdb-(\d+)|tvdb-(\d+))/s(\d+)e(\d+)", key or "")
    if m:
        ids = {"tmdb": int(m.group(2))} if m.group(2) else {"tvdb": int(m.group(3))} if m.group(3) else {"imdb": m.group(1)}
        return {"kind": "episode", "ids": ids, "season": int(m.group(4)), "episode": int(m.group(5))}
    return {}


def identify(video: Path, root: str = "", matches: dict | None = None, looked_up: dict | None = None,
             listed: dict[str, set[str]] | None = None) -> dict:
    """What a file is (see _identify), with a part's number taken off a film's name: "Some Film cd1.avi" and
    "Some Film cd2.avi" with no year in their names were two films called "Some Film cd1" and "Some Film cd2",
    looked up by those names, and never joined as the two halves of one film."""
    found = _identify(video, root, matches, looked_up, listed)
    title = found.get("title")
    m = _PART.search(title) if found.get("kind") == "movie" and isinstance(title, str) and _PART.search(video.stem) else None
    # ("Part 1" is left alone: with no year to go by, "Deathly Hallows Part 1" and "Part 2" are two films.)
    if m and fk._tidy(title[:m.start()]) and not re.search(r"part", m.group(0), re.I):
        found = {**found, "title": fk._tidy(title[:m.start()])}
    return found


def show_home(video: Path, root: str) -> Path | None:
    """The folder that holds all of an episode's show: its own, or the one above its season's folder. None when that
    is the media folder itself, which holds more than one show."""
    home = video.parent
    while home.name and str(home) != str(Path(root)) and fk._SEASON_DIR.fullmatch(fk._tidy(home.name)):
        home = home.parent
    return home if root and Path(root) in home.parents else None


@functools.lru_cache(maxsize=20_000)
def called(video: str, root: str) -> str:
    """What a file's own names call its title, to tell one show's episodes from another's in the same folder. Only its
    path is looked at, never the disk."""
    inside = root and video.startswith(str(Path(root)) + os.sep)
    return lookup_mod.norm(fk.identify(str(Path(video).relative_to(root)) if inside else video, None, None).get("title") or "")


def _identify(video: Path, root: str = "", matches: dict | None = None, looked_up: dict | None = None,
              listed: dict[str, set[str]] | None = None) -> dict:
    """What a file is: the owner's own pick first, then names and .nfo files, then an earlier lookup."""
    rel = str(video.relative_to(root)) if root and str(video).startswith(str(Path(root)) + os.sep) else video.name
    nfo, show_nfo = nfo_for(video, listed)
    found = fk.identify(rel if root else str(video), nfo, show_nfo)
    picked = (matches or {}).get(str(video))
    if isinstance(picked, dict) and picked.get("key"):
        got = from_key(picked["key"])
        if got:
            return {**found, **got, "key": picked["key"], "title": picked.get("title") or found["title"],
                    "year": picked.get("year", found.get("year")), "by": "viewer"}
    if found["kind"] == "episode" and found["season"] is not None and found["episode"] is not None and matches:
        for folder in video.parents:  # the owner's pick for a whole show, also for episodes added since
            pick = matches.get(str(folder))
            if isinstance(pick, dict) and pick.get("show") and pick.get("called") == called(str(video), root):
                key = f"tv/{pick['show']}/s{found['season']:02}e{found['episode']:02}"
                if got := from_key(key):
                    return {**found, **got, "key": key, "title": pick.get("title") or found["title"],
                            "year": pick.get("year") or found.get("year"), "by": "viewer"}
    if found["key"] is None and looked_up:
        hit = looked_up.get(str(video))
        if isinstance(hit, dict) and hit.get("ids"):
            ids = hit["ids"]
            if hit.get("by") == "arr" and hit.get("kind") == "movie":
                found = {**found, "kind": "movie", "season": None, "episode": None}
            elif hit.get("by") == "arr" and isinstance(hit.get("episode"), int) and (
                    found["kind"] != "episode" or found["season"] is None or found["episode"] is None):
                # (an anime's running number, or a daily show's date: Sonarr knows the season and episode)
                found = {**found, "kind": "episode", "season": hit.get("season"), "episode": hit["episode"]}
            if found["kind"] == "episode":
                show = ids.get("imdb") or (f"tmdb-{ids['tmdb']}" if ids.get("tmdb") else None) or \
                    (f"tvdb-{ids['tvdb']}" if ids.get("tvdb") else None)
                key = (f"tv/{show}/s{found['season']:02}e{found['episode']:02}"
                       if show and found["season"] is not None and found["episode"] is not None else None)
            else:
                key = f"movies/{ids['imdb']}" if ids.get("imdb") else f"movies/tmdb-{ids['tmdb']}" if ids.get("tmdb") else None
            if key:
                return {**found, "ids": ids, "key": key, "title": hit.get("title") or found["title"],
                        "year": hit.get("year") or found["year"], "by": hit.get("by") or "name"}
    if found["kind"] == "episode" and found.get("title"):  # read from the names alone: no pick, no lookup
        return {**found, "shown": _as_its_folder_spells(video, found["title"])}
    return found


def follow_moves(found_videos: list[Path], matches: dict) -> dict:
    """The owner's picks (Fix match) whose file has moved: {old path: new path}. A pick is kept by the file's path, so
    a renamed or moved folder lost it and the title went back to a guess. A file is the same one when nothing is at
    the old path any more and the new one has the old one's name and exact size (kept with each pick since 0.4.9)."""
    gone: dict[str, list[str]] = {}
    for old, pick in matches.items():
        if isinstance(pick, dict) and isinstance(pick.get("size"), int) and not os.path.lexists(old):
            gone.setdefault(Path(old).name, []).append(old)
    moved: dict[str, str] = {}
    for video in found_videos:
        olds = gone.get(video.name)
        if not olds or str(video) in matches:
            continue
        try:
            size = video.stat().st_size
        except OSError:
            continue
        same = [old for old in olds if matches[old]["size"] == size]
        if len(same) == 1:
            moved[same[0]] = str(video)
            olds.remove(same[0])
    return moved


def scan(roots: list[str], matches: dict | None = None, looked_up: dict | None = None,
         extras: list[Path] | None = None, moved: dict | None = None, strays: list[Path] | None = None,
         codes: tuple[str, ...] = (), told: dict | None = None,
         learned: dict | None = None) -> tuple[list[MediaItem], list[dict]]:
    """Every title in the folders, and what still needs a lookup: [{"path", "title", "year", "kind"}]. The extras
    beside titles go in `extras`, and the owner's picks that followed their file to a new place in `moved` ({old
    path: new path}), if given. `told`: what Radarr and Sonarr said (see told()); what that settles goes in `learned`."""
    items, todo, seen = [], [], {}
    listed: dict[str, set[str]] = {}
    found_videos = list(videos(roots, extras, strays, codes, listed))
    matches = dict(matches or {})
    for old, new in follow_moves(found_videos, matches).items():
        matches[new] = matches.pop(old)
        if moved is not None:
            moved[old] = new
        for root in roots:  # and the pick for its whole show, when the show's folder was the one renamed or moved
            home = show_home(Path(old), root)
            to = next((h for r in roots if (h := show_home(Path(new), r))), None)
            if home and to and isinstance(matches.get(str(home)), dict) and not home.exists() and str(to) not in matches:
                matches[str(to)] = matches.pop(str(home))
                if moved is not None:
                    moved[str(home)] = str(to)
    root_of = {v: next((r for r in roots if str(v).startswith(str(Path(r)) + os.sep)), "") for v in found_videos}
    if told:
        news = _learn(found_videos, told, looked_up or {}, root_of)
        looked_up = {**(looked_up or {}), **news}
        if learned is not None:
            learned.update(news)
    ids = {v: identify(v, root_of[v], matches, looked_up, listed) for v in found_videos}

    def same(v: Path) -> tuple:  # what the file's own name, tags and .nfo say (a lookup or a fix names only one part)
        found = identify(v, root_of[v], listed=listed)
        return (found["key"], found.get("title"), found.get("year"), found.get("season"), found.get("episode"))
    # A film split into parts (Movie - pt1.mkv, Movie - pt2.mkv) is one title, as in Plex: its later parts join the
    # first part's title instead of becoming titles of their own. Only files the names say are the same title:
    # "Deathly Hallows Part 1" and "Part 2" in one folder are two films.
    later: dict[Path, Path] = {}
    for group in stacked(found_videos):
        if len(group) > 1 and len({same(v) for v in group}) == 1:
            for part in group[1:]:
                later[part] = group[0]
    firsts: dict[Path, MediaItem] = {}
    for video in found_videos:
        if video in later:
            continue
        root = root_of[video]
        found = ids[video]
        # Two versions of one title in one folder (a 4K and a 1080p file) are one title, as in Plex.
        group = (str(video.parent), found["key"] or (found["title"], found.get("year"), found.get("season"), found.get("episode")))
        if found["kind"] == "movie" and group in seen:
            seen[group].files.append(str(video))
            firsts[video] = seen[group]
            continue
        it = to_item(video, found, root)
        if found["kind"] == "movie":
            seen[group] = it
        firsts[video] = it
        items.append(it)
        first = found.get("episode")
        if found["kind"] == "episode" and isinstance(first, int):  # a file holding several episodes: one title each
            items += [to_item(video, found, root, n) for n in range(first + 1, last_episode(video.stem, first) + 1)]
        if found["key"] is None and found.get("title") and found.get("by") != "viewer":
            todo.append({"path": str(video), "title": found["title"], "year": found.get("year"), "kind": found["kind"]})
        elif found.get("by") == "name" and lookup_mod.outdated((looked_up or {}).get(str(video))):
            own = identify(video, root, listed=listed)  # looked up again by what its own name says
            if own["key"] is None and own.get("title"):
                todo.append({"path": str(video), "title": own["title"], "year": own.get("year"), "kind": own["kind"]})
    for part, first in later.items():
        if first in firsts:
            firsts[first].files.append(str(part))
    for it in {id(x): x for x in firsts.values()}.values():
        it.files.sort(key=lambda f: (_part_order(f), f))
    return items, todo


def _part_order(path: str) -> int:
    m = _PART.search(Path(path).stem)
    return int(m.group(1)) if m else 0
