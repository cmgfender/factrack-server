"""Factrack for Python apps: fetch, pick (Light / Medium / Heavy), fit to your copy, render as subtitles.

Standard library only, one file, so it can also be copied into a project. This is the reference
implementation: the JavaScript and Dart libraries must give identical results on tests/vectors.

    import factrack_client as fk
    bundle = fk.fetch_bundle("tt0111161")                       # every note + the official master
    track = fk.compile_track(bundle, level="light")              # what to show
    track, stats = fk.sync(track, fk.parse_srt(open("movie.en.srt").read()))  # fit it to this copy
    fk.notes_at(track, position_ms)                              # notes on screen right now
    open("movie.zxx.srt", "w").write(fk.to_srt(track))           # or as a subtitle file

Or skip all of that: fk.fetch_track("tt0111161", level="light") is one GET of a prebuilt file.
"""

from __future__ import annotations

import bisect
import copy
import functools
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter

__all__ = [
    "DIST", "LEVELS", "SETS", "CATEGORIES", "CATEGORY_GROUPS", "expand_categories", "SOURCES", "COMMUNITY_REPO", "title_path", "contribute_url", "fetch_index", "fetch_ratings", "rate_url", "fetch_bundle", "fetch_track", "compile_track",
    "languages", "note_text", "unchecked", "UNCHECKED_LABEL", "UNCHECKED_WARNING", "sync", "merge_bundles", "merge_all", "repo_base", "usable", "columns", "is_wide", "notes_at", "to_srt", "to_vtt", "to_combined_srt", "parse_srt", "parse_vtt", "normalize",
    "similar", "TIERS", "TIER_NAMES", "quality", "fetch_quality", "proof_issues", "same_fact", "master_fingerprint", "rank", "note_votes", "liked", "voted_off", "Session", "open_session", "TS_ZERO", "identify", "hash_parts", "file_hash", "VIDEO_EXTENSIONS",
    "Follower", "pick_session", "PLAYBACK_STATES", "JUMP_MS", "EASE_MS", "STALE_MS",
]

COMMUNITY_REPO = "cmgfender/factrack"
DIST = f"https://raw.githubusercontent.com/{COMMUNITY_REPO}/dist"
LEVELS = {"light": 12 * 60_000, "medium": 5 * 60_000, "heavy": 20_000}  # least time between two notes' starts
SETS = ("official", "all")
# Where notes come from. community: the shared repository. server: your own factrack-server only.
# both: your server, which adds the community notes fitted to its copy; the community if the server has none.
SOURCES = ("community", "server", "both")
DEFAULT_SET, DEFAULT_LEVEL, DEFAULT_LANG = "official", "medium", "en"
# What kind of fact a note is, in groups an app can offer as switches. A note without one counts as "other".
CATEGORY_GROUPS = {
    "trivia": ["production", "cast", "music", "location", "adaptation", "history", "reception"],
    "goofs": ["continuity", "factual-error", "crew-visible", "anachronism", "revealing-mistake"],
    "details": ["easter-egg", "reference", "quote"],
    "other": ["other"],
}
CATEGORIES = {  # names to show people
    "production": "Behind the scenes", "cast": "Cast and casting", "music": "Music and sound",
    "location": "Filming locations", "adaptation": "Changes from the source material", "history": "The real history",
    "reception": "Box office and awards", "continuity": "Continuity errors", "factual-error": "Factual errors",
    "crew-visible": "Crew or equipment in shot", "anachronism": "Anachronisms",
    "revealing-mistake": "Revealing mistakes", "easter-egg": "Easter eggs and hidden details",
    "reference": "References and homages", "quote": "About this line", "other": "Other",
}
TITLE_FIELDS = ("title", "ids", "episode", "reference", "editions", "license")

# ---------------------------------------------------------------- where things live


_KEY = re.compile(r"(tt\d{1,12}|tmdb-\d{1,12})")
_SHOW_KEY = re.compile(r"(tt\d{1,12}|tmdb-\d{1,12}|tvdb-\d{1,12})")  # SPEC 2: a show may also go by its TVDB id


def title_path(imdb: str, season: int | None = None, episode: int | None = None) -> str:
    """movies/tt0111161, or tv/tt0903747/s01e02. Raises ValueError for an id that isn't an IMDb id (tt…) or
    tmdb-{id} (a show may also be tvdb-{id}), or a season without an episode (or the other way round)."""
    if not isinstance(imdb, str) or not (_SHOW_KEY if season is not None or episode is not None else _KEY).fullmatch(imdb):
        raise ValueError(f"not a title id: {imdb!r} (expected an IMDb id like tt0111161, or tmdb-123)")
    if (season is None) != (episode is None):
        raise ValueError("give both season and episode for an episode, or neither for a movie")
    if season is not None:
        if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in (season, episode)):
            raise ValueError("season and episode must be whole numbers, 0 or more")
        return f"tv/{imdb}/s{season:02}e{episode:02}"
    return f"movies/{imdb}"


def _number(text: str):
    """SPEC 11.1: JSON has one kind of number, so 1000.0 in a file is the whole number 1000 (as it already is to a
    JavaScript or Swift reader). Without this a note timed `1000.0` would be shown by some apps and not others."""
    f = float(text)
    return int(f) if f.is_integer() and abs(f) < 2 ** 53 else f


MAX_FILE_BYTES = 16 << 20  # SPEC 12: refuse a file larger than 16 MB ...
MAX_NOTES = 10_000  # ... or a bundle with more than 10,000 notes


def _get_json(url: str, timeout: float = 20):
    req = urllib.request.Request(url, headers={"User-Agent": "factrack-client"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(MAX_FILE_BYTES + 1)  # a broken or hostile repository can't fill the memory
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise OSError(f"Factrack: {url} answered {e.code}") from e
    except (urllib.error.URLError, OSError) as e:  # refused, no such host, timed out
        raise OSError(f"Factrack: couldn't reach {url} ({getattr(e, 'reason', e)})") from e
    if len(body) > MAX_FILE_BYTES:
        raise OSError(f"Factrack: {url} is larger than 16 MB, so it was refused")
    try:
        data = json.loads(body.decode("utf-8"), parse_float=_number)
    except (ValueError, RecursionError) as e:
        raise OSError(f"Factrack: {url} didn't send Factrack data (is the address right?)") from e
    if isinstance(data, dict) and isinstance(data.get("notes"), list) and len(data["notes"]) > MAX_NOTES:
        raise OSError(f"Factrack: {url} has more than {MAX_NOTES:,} notes, so it was refused")
    return data


def fetch_index(base: str = DIST) -> dict:
    """Every title with notes, its languages and how many notes each level shows."""
    return _get_json(f"{base}/index.json") or {"titles": []}


def fetch_ratings(imdb: str, season: int | None = None, episode: int | None = None, base: str = DIST) -> dict:
    """The community's 👍/👎 for a title's notes: {"issue": url, "notes": {id: {"url", "up", "down"}}}. Not part of
    the format, only a hint: {"notes": {}} when a repository has none, and never an error for a missing file."""
    try:
        got = _get_json(f"{base}/{title_path(imdb, season, episode)}/ratings.json")
    except (OSError, ValueError):
        got = None
    return got if isinstance(got, dict) and isinstance(got.get("notes"), dict) else {"notes": {}}


def rate_url(note_id: str, ratings: dict) -> str | None:
    """Where a viewer rates this note (👍 or 👎 on GitHub): show it as a "Rate this note" button or a QR code
    next to the contribute link. None when the note can't be rated yet."""
    v = ((ratings or {}).get("notes") or {}).get(note_id)
    url = v.get("url") if isinstance(v, dict) else None
    return url if isinstance(url, str) and url.startswith("https://github.com/") else None


def repo_base(repo: str) -> str:
    """Where a note repository's files are read from: "owner/name" (on GitHub) or a files URL as is."""
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return f"https://raw.githubusercontent.com/{repo}/dist"
    return repo.rstrip("/")


def _community(path: str, file: str, base: str, extra, cues, pick: dict | None):
    """The community's file for a title: one GET from `base`, or with `extra` repositories, every repository's
    bundle merged (see merge_all) and, for a track, compiled here."""
    if not extra and not (pick and _narrows(pick)):
        return _get_json(f"{base}/{path}/{file}")
    bundles = []
    for b in [base, *extra]:
        try:
            bundles.append(_get_json(f"{repo_base(b)}/{path}/bundle.json"))
        except (urllib.error.URLError, OSError, ValueError):
            if b == base:
                raise
    merged = merge_all(bundles, cues)
    if merged is None or pick is None:
        return merged
    return compile_track(merged, **pick)


def _narrows(pick: dict) -> bool:
    """Does a pick ask for only some categories, or no spoilers? The ready-made files have every kind of note."""
    return bool(pick.get("categories")) or pick.get("spoilers") is False


def _pick_query(categories, spoilers: bool) -> str:
    """The server's ?categories= and ?spoilers= (SPEC 10), left out when they don't narrow anything."""
    q = f"&categories={','.join(categories)}" if categories else ""
    return q + ("" if spoilers else "&spoilers=false")


def _from(source: str, server: str | None, server_path: str, community):
    if source not in SOURCES:
        raise ValueError(f"source must be one of {', '.join(SOURCES)}")
    if source == "community":
        return community()
    if not server:
        raise ValueError(f"source={source!r} needs server=, the address of your factrack-server")
    sep = "&" if "?" in server_path else "?"
    try:
        found = _get_json(f"{server.rstrip('/')}/api/v1/tracks/{server_path}{sep}source={source}")
    except (urllib.error.URLError, OSError, ValueError):
        if source == "server":
            raise
        found = None  # server down: the community still works
    if found is not None or source == "server":
        return found
    return community()


def fetch_bundle(imdb: str, season: int | None = None, episode: int | None = None, base: str = DIST,
                 source: str = "community", server: str | None = None, extra=(), cues=None) -> dict | None:
    """The title, its official master and every note, or None if nobody has written notes for it yet.

    `extra`: more note repositories ("owner/name" or a files URL), read after `base` and merged with it. Pass
    `cues` (this copy's dialogue, from parse_srt) so notes timed on a different copy can be fitted and added."""
    path = title_path(imdb, season, episode)
    return _from(source, server, f"{path}/bundle",
                 lambda: _community(path, "bundle.json", base, extra, cues, None))


def fetch_track(imdb: str, season: int | None = None, episode: int | None = None, set: str = DEFAULT_SET,
                level: str = DEFAULT_LEVEL, lang: str = DEFAULT_LANG, base: str = DIST,
                source: str = "community", server: str | None = None, extra=(), cues=None, categories=None,
                spoilers: bool = True, edition: str | None = None, duration_ms: int | None = None) -> dict | None:
    """A ready-to-play track: one GET, nothing to compute (with `extra` repositories, built here from them all).

    `categories` (e.g. ["goofs"]) and `spoilers=False` pick as compile_track does; from the community that reads
    the title's bundle and picks here, because the ready-made files hold every kind of note.
    Pass `cues` (this copy's dialogue, from parse_srt) to get it already fitted to this copy, from any source: the
    same as calling sync on the result. Call sync yourself instead when you want its stats.
    Without `cues`, pass what you know of the copy, its `edition` name (e.g. "Theatrical Cut") or its running time
    `duration_ms`, and a title timed on another cut is moved to this one (to_cut, SPEC 6.7)."""
    path = title_path(imdb, season, episode)
    categories = list(categories or [])
    expand_categories(categories)  # an unknown name is an error here, whatever the source (SPEC 3.3)
    pick = {"set": set, "level": level, "lang": lang}
    if categories or not spoilers:
        pick.update(categories=categories, spoilers=spoilers)
    track = _from(source, server, f"{path}?set={set}&level={level}&lang={lang}{_pick_query(categories, spoilers)}",
                  lambda: _community(path, f"{set}-{level}.{lang}.json", base, extra, cues, pick))
    if track is not None and cues:
        return sync(track, cues, edition, duration_ms)[0]
    if track is not None and (edition or duration_ms):
        return to_cut(track, edition, duration_ms)[0]
    return track


AI_ORIGIN_ANSWER = "An AI, and I checked it against the proof"  # the issue form's wording
SPOILER_ANSWER = "Yes, it gives away something later"


def _title_key(title: dict) -> str:
    """SPEC 2: the IMDb id, else tmdb-{id}, else (a show) tvdb-{id}; the form's ID field takes any of them."""
    ids = title.get("ids") if isinstance(title.get("ids"), dict) else {}
    if ids.get("imdb"):
        return str(ids["imdb"])
    if ids.get("tmdb"):
        return f"tmdb-{ids['tmdb']}"
    return f"tvdb-{ids['tvdb']}" if ids.get("tvdb") and title.get("episode") else ""


def contribute_params(note: dict, title: dict) -> list[tuple[str, str]]:
    """The fields of the community's "Add a trivia note" form, filled in from a note (see contribute_url)."""
    ms = note["start_ms"]
    src = _dict((_list(note.get("sources")) or [{}])[0])
    ep = _dict(title.get("episode"))
    ep = ep if _int(ep.get("season"), 0) and _int(ep.get("episode"), 0) else None  # a damaged title: no episode
    return [
        ("template", "note.yml"), ("labels", "note"), ("title", "Note: " + note["text"][:60]),
        ("imdb", _title_key(title)), ("film", _str(title.get("title"), "")),
        ("episode", f"S{ep['season']:02}E{ep['episode']:02}" if ep else ""),
        ("time", f"{ms // 3_600_000}:{ms // 60_000 % 60:02}:{ms // 1000 % 60:02}"),
        ("line", _dict(note.get("anchor")).get("text") or ""), ("text", note["text"]),
        ("source", src.get("name") or ""), ("url", src.get("url") or ""), ("quote", src.get("quote") or ""),
        ("category", _str(note.get("category"), "other")),
        ("lang", _str(note.get("lang"), "") or _str(title.get("language"), DEFAULT_LANG)),
        ("origin", AI_ORIGIN_ANSWER if note.get("origin") == "ai" else "Me"),
    ] + ([("spoiler", SPOILER_ANSWER)] if note.get("spoiler") is True else [])


def contribute_url(note: dict, title: dict, repo: str = COMMUNITY_REPO) -> str:
    """A link that opens the community's "Add a trivia note" form already filled in with this note, its moment
    and its proof. Submitting it makes the pull request; nobody needs git. `title` is the bundle or track the note
    came from. Show it as a button, or as a QR code on a TV."""
    return f"https://github.com/{repo}/issues/new?" + urllib.parse.urlencode(contribute_params(note, title))


# ---------------------------------------------------------------- picking notes


def _int(v, least: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= least


def _list(v) -> list:
    """A list as it is; anything else (a file where `notes` is a number, say) reads as empty, never an error."""
    return v if isinstance(v, list) else []


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _runtime(doc):
    return _dict(_dict(doc).get("reference")).get("runtime_ms")


def usable(note) -> bool:
    """Can a reader use this note at all? Anything else is skipped, never an error (SPEC 11.1)."""
    return (isinstance(note, dict) and isinstance(note.get("id"), str) and note["id"] != ""
            and _int(note.get("start_ms"), 0) and _int(note.get("duration_ms"), 1)
            and isinstance(note.get("text"), str) and note["text"] != "")


def _str(v, default: str) -> str:
    return v if isinstance(v, str) and v else default


def _translations(note: dict) -> dict:
    t = note.get("translations")
    return t if isinstance(t, dict) else {}


def note_text(note: dict, lang: str) -> dict | None:
    """The note's wording in `lang` as {text, origin, reviewed[, translated_from]}, or None.
    Read tolerantly: a missing origin counts as "ai", anything but true as not reviewed."""
    own = _str(note.get("lang"), DEFAULT_LANG)
    if own == lang:
        return {"text": note["text"], "origin": _str(note.get("origin"), "ai"), "reviewed": note.get("reviewed") is True}
    tr = _translations(note).get(lang)
    if isinstance(tr, dict) and isinstance(tr.get("text"), str) and tr["text"]:
        return {"text": tr["text"], "origin": _str(tr.get("origin"), "ai"), "reviewed": tr.get("reviewed") is True,
                "translated_from": own}
    return None


def ranked(bundle: dict, which: str) -> list[dict]:
    """Candidates, best first. official: the master's order. all: the master, then every other note."""
    by_id = {}
    for n in _list(bundle.get("notes")):
        if usable(n) and n["id"] not in by_id:  # the first note with an id wins
            by_id[n["id"]] = n
    official, listed = [], set()
    for i in _list(bundle.get("official")):
        if isinstance(i, str) and i in by_id and i not in listed:
            official.append(by_id[i])
            listed.add(i)
    if which == "official":
        return official
    seen = {n["id"] for n in official}
    rest = sorted((n for n in by_id.values() if n["id"] not in seen),
                  key=lambda n: (n.get("reviewed") is not True, n.get("origin") != "human", n["start_ms"], n["id"]))
    return official + rest


def expand_categories(names) -> list[str]:
    """Categories and group names (e.g. ["goofs", "music"]) to the sorted list of categories they cover."""
    out: set[str] = set()
    for name in names:
        if name in CATEGORY_GROUPS:
            out.update(CATEGORY_GROUPS[name])
        elif name in CATEGORIES:
            out.add(name)
        else:
            raise ValueError(f"unknown category {name!r}; use one of {', '.join([*CATEGORY_GROUPS, *CATEGORIES])}")
    return sorted(out)


def compile_track(bundle: dict, set: str = DEFAULT_SET, level: str = DEFAULT_LEVEL,
                  lang: str = DEFAULT_LANG, categories=None, spoilers: bool = True) -> dict:
    """Pick the notes for one set, level and language, optionally only some categories or groups
    (e.g. ["goofs"]). Returns a ready-to-play track (factrack/0.2)."""
    if set not in SETS:
        raise ValueError(f"set must be one of {SETS}")
    if level not in LEVELS:
        raise ValueError(f"level must be one of {tuple(LEVELS)}")
    wanted = expand_categories(categories) if categories else None
    if set == "official" and not ranked(bundle, "official"):
        set = "all"  # nobody has checked and ranked this title's notes yet: show them all rather than none
    gap = LEVELS[level]
    chosen: list[dict] = []
    for note in ranked(bundle, set):
        if wanted is not None and _str(note.get("category"), "other") not in wanted:
            continue
        if not spoilers and note.get("spoiler") is True:  # it gives away something that happens later
            continue
        words = note_text(note, lang)
        if words is None:
            continue
        s, e = note["start_ms"], note["start_ms"] + note["duration_ms"]
        if any(abs(s - c["start_ms"]) < gap or (s < c["start_ms"] + c["duration_ms"] and c["start_ms"] < e)
               for c in chosen):
            continue
        out = {k: v for k, v in note.items() if k not in ("lang", "translations", "author", "format")}
        out.update(words)
        chosen.append(out)
    chosen.sort(key=lambda n: (n["start_ms"], n["id"]))
    track = {"format": "factrack/0.2"}
    track.update({k: bundle[k] for k in TITLE_FIELDS if k in bundle})
    selection = {"set": set, "level": level}
    if wanted is not None:
        selection["categories"] = wanted
    if not spoilers:
        selection["spoilers"] = False
    track.update(language=lang, selection=selection, notes=chosen)
    return track


def languages(bundle: dict) -> list[str]:
    langs = set()
    for n in _list(bundle.get("notes")):
        if not usable(n):
            continue
        langs.add(_str(n.get("lang"), DEFAULT_LANG))
        langs.update(k for k, v in _translations(n).items()
                     if isinstance(v, dict) and isinstance(v.get("text"), str) and v["text"])
    return sorted(langs)


def notes_at(track: dict | None, ms: int) -> list[dict]:
    """Notes on screen at `ms` (zero or one in a compiled track). A title nobody has written notes for (None) has
    none, so a player can call this on every tick without checking first."""
    if not track or isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms != ms:
        return []
    return [n for n in _list(track.get("notes")) if usable(n) and n["start_ms"] <= ms < n["start_ms"] + n["duration_ms"]]


# ---------------------------------------------------------------- matching dialogue lines

FOLD_FROM = ("ςàáâãäåçèéêëìíîïñòóôõöùúûüýÿāăąćĉċčďēĕėęěĝğġģĥĩīĭįĵķĺļľŀńņňŉōŏőŕŗřśŝşšţťũūŭůűųŵŷźżžſơưǎǐǒǔǖǘǚǜǟǡǧǩǫǭǰǵǹǻ"
             "ȁȃȅȇȉȋȍȏȑȓȕȗșțȟȧȩȫȭȯȱȳ")
FOLD_TO = "σaaaaaaceeeeiiiinooooouuuuyyaaaccccdeeeeegggghiiiijkllllnnnnooorrrssssttuuuuuuwyzzzsouaiouuuuuaagkoojgnaaaeeiioorruusthaeooooy"
_FOLD = str.maketrans(FOLD_FROM, FOLD_TO)


# Chinese and Japanese write without spaces between words, so each of their characters counts as a word when
# matching lines, may start a new subtitle line, and takes two columns of width (SPEC 2, "Wide scripts").
WIDE = ((0x2E80, 0x2FFF), (0x3001, 0x303F), (0x3040, 0x31FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF),
        (0xF900, 0xFAFF), (0xFE30, 0xFE4F), (0xFF00, 0xFFEF), (0x20000, 0x3FFFF))


def is_wide(ch: str) -> bool:
    o = ord(ch)
    return o >= 0x2E80 and any(a <= o <= b for a, b in WIDE)  # most text is below every wide range: answer at once


def normalize(text: str) -> list[str]:
    """Words of a line for matching: lowercase, accents folded, anything but letters and digits is a space."""
    return list(_words(text))


_ASCII_WORD = re.compile("[a-z0-9]+")


# Enough for a long film's single lines and pairs without retaining many previous films.
@functools.lru_cache(maxsize=1 << 14)
def _words(text: str) -> tuple[str, ...]:
    # Fitting compares each note's lines with every dialogue line near it, so the same line is read many times.
    s = text.lower()
    if s.isascii():
        return tuple(_ASCII_WORD.findall(s))
    s = s.translate(_FOLD)
    return tuple("".join((f" {ch} " if is_wide(ch) else ch) if ch.isalnum() else " " for ch in s).split())


def similar(a: str, b: str) -> bool:
    """Do two subtitle lines say the same thing? Tolerates splits, small rewordings and punctuation."""
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    if wa == wb:
        return True
    short, long_ = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    if len(short) < 3:
        return False
    if f" {' '.join(short)} " in f" {' '.join(long_)} ":
        return True
    pool: dict[str, int] = {}
    for w in long_:
        pool[w] = pool.get(w, 0) + 1
    common = 0
    for w in short:
        if pool.get(w):
            pool[w] -= 1
            common += 1
    if len(short) >= 4 and common * 10 >= 9 * len(short):
        return True
    return common * 2 * 10 >= 8 * (len(short) + len(long_))


# ---------------------------------------------------------------- fitting to a copy

AGREE_MS = 1500  # neighbouring shifts this close count as the same shift
WINDOW_MS = 15 * 60_000  # look for an anchor line this far either side of where it's expected
JOIN_GAP_MS = 1500  # two back-to-back cues this close may be one line split in two
WRONG_LINE_MS = 10_000  # a match this far off from both (agreeing) neighbours found the wrong copy of a line
BESIDE_MS = 5000  # how far from where its note was matched a line beside it is looked for
WRONG_RATIO = 4  # ... or, when the neighbours drift apart, this many times further off than they are from each other
NEAR_MIN_WORDS = 2  # a one-word near line is never tried
ANYWHERE_MIN_WORDS = 3  # a line looked for in the whole copy needs this many words
ENOUGH_NOTES = 8  # with this many notes to go by, one or two matches among many absences are chance
BEFORE_START_MS = 20_000  # a note moved back past a copy's start by this much isn't in it (a trimmed logo is shorter)
LONG_CUT_MS = 20 * 60_000  # few copies lack this much in one go; an incomplete subtitle file does
ORDER_SLACK_MS = 5000  # notes pinned to neighbouring lines may trade places by this much
LONG_ODDS = 20  # a clock with this many times more subtitles behind it outweighs a line that disagrees


class _Lines:
    """Narrow the search without changing similar(). Build the pair index only if single cues fail."""
    def __init__(self, lines):
        self.lines = lines  # in order of time (see fitting_cues)
        self.starts = [start for start, _ in lines]
        self.by_word = None

    def candidates(self, text, low=None, high=None):
        """The lines worth asking similar() about, of those that start from `low` to `high`."""
        query = _words(text)
        if not query:
            return
        first = 0 if low is None else bisect.bisect_left(self.starts, low)
        end = len(self.lines) if high is None else bisect.bisect_right(self.starts, high)
        if len(self.lines) < 32 or len(self.lines) > 20000:
            yield from self.lines[first:end]
            return
        if self.by_word is None:
            self.by_word = {}
            self.short = {}
            self.sizes = []
            for i, (_, line) in enumerate(self.lines):
                words = _words(line)
                self.sizes.append(len(words))
                if len(words) < 3:
                    self.short.setdefault(words, []).append(i)
                else:
                    # Keep repeated occurrences. Even "no no no" can be an exact match.
                    for word in words:
                        self.by_word.setdefault(word, []).append(i)

        def within(found):
            return found[bisect.bisect_left(found, first):bisect.bisect_left(found, end)]

        if len(query) < 3:
            # One or two words can match only a whole, identical normalized line.
            for i in within(self.short.get(query, [])):
                yield self.lines[i]
            return
        # For two lines of at least three words, every similarity rule requires at least three shared occurrences,
        # and as many as four fifths of the shorter line. This is an upper bound. similar() still decides.
        counts = Counter()
        for word in set(query):
            counts.update(within(self.by_word.get(word, [])))
        for i, count in counts.items():
            if count >= 3 and 5 * count >= 4 * min(len(query), self.sizes[i]):
                yield self.lines[i]


def _candidates(cues: list[dict]) -> list[_Lines]:
    singles = [(c["start_ms"], c["text"]) for c in cues]
    pairs = [(a["start_ms"], a["text"] + " " + b["text"]) for a, b in zip(cues, cues[1:])
             if b["start_ms"] - a["end_ms"] <= JOIN_GAP_MS]
    return [_Lines(singles), _Lines(pairs)]


def _match(text: str, expected: int | None, groups) -> tuple[str, int | None]:
    """Where this copy says `text`, within 15 minutes of `expected` (anywhere when None): single cues first,
    then joined pairs.

    Returns ("one", start) for exactly one place, ("many", None) when the line is said in several places (a
    repeated line like "Zihuatanejo." can't pin a moment), or ("none", None). Cues that all start within
    AGREE_MS are one place, the first of them: a line split over two cues, or a file that has every cue twice.
    """
    for group in groups:
        first = last = None
        near = () if expected is None else (expected - WINDOW_MS, expected + WINDOW_MS)
        for start, line in group.candidates(text, *near):
            if similar(text, line):
                first = start if first is None else min(first, start)
                last = start if last is None else max(last, start)
                if last - first > AGREE_MS:
                    return "many", None
        if first is not None:
            return "one", first
    return "none", None


def _one_split_line(text: str, cues: list[dict], singles: _Lines) -> int | None:
    """Resolve competing fragments only if they form one complete, consecutive line in the whole movie."""
    words = _words(text)
    if len(words) < 6 or len(set(words)) < 4:
        return None
    hits = []
    for start, line in singles.candidates(text):
        if similar(text, line):
            hits.append(start)
            if len(hits) > 3:
                return None
    if not hits or len(set(hits)) != len(hits):
        return None
    hits.sort()
    i = bisect.bisect_left(cues, hits[0], key=lambda c: c["start_ms"])
    if len(hits) == 1:
        # A one- or two-word fragment does not count as a match by itself.
        runs = [cues[max(0, i - 1):i + 1], cues[i:i + 2]]
    else:
        run = cues[i:i + len(hits)]
        if [c["start_ms"] for c in run] != hits:
            return None
        runs = [run]
    complete = []
    for run in runs:
        if run[-1]["start_ms"] - run[0]["start_ms"] > WRONG_LINE_MS:
            continue
        if any(not 0 <= b["start_ms"] - a["end_ms"] <= JOIN_GAP_MS for a, b in zip(run, run[1:])):
            continue
        fragments = [_words(c["text"]) for c in run]
        if len(set(fragments)) > 1 and tuple(w for part in fragments for w in part) == words:
            complete.append(run[0]["start_ms"])
    return complete[0] if len(complete) == 1 else None


def _cue_time(value):
    # Stay in the range where a timestamp can be scaled exactly across clients.
    return _int(value, 0) and value <= 2**53 - 1


def _anchors(note: dict) -> list[tuple[str, int]]:
    # Read tolerantly (SPEC 11.1): an anchor that isn't an object, a line whose text isn't a string or whose time
    # isn't a whole number from 0 up, is simply not a line to look for.
    a = _dict(note.get("anchor"))
    text = a.get("text") if isinstance(a.get("text"), str) else ""
    out = [(text, a["cue_start_ms"] if _cue_time(a.get("cue_start_ms")) else note["start_ms"])]
    # A one-word near line ("No!", "Ryan.") is said all through a film and can only match exactly, so
    # finding it once nearby proves nothing: it is skipped.
    out += [(x["text"], x["cue_start_ms"]) for x in _list(a.get("near"))
            if isinstance(x, dict) and isinstance(x.get("text"), str) and _cue_time(x.get("cue_start_ms"))
            and len(_words(x["text"])) >= NEAR_MIN_WORDS]
    return [(t, ms) for t, ms in out if t]


SPEEDS = (1.0, 24000 / 25025, 25025 / 24000)  # same speed; film shown at PAL 25 fps; PAL slowed to film


def _cue_ok(c) -> bool:
    return (isinstance(c, dict) and isinstance(c.get("text"), str) and bool(c["text"].strip())
            and _cue_time(c.get("start_ms")) and _cue_time(c.get("end_ms")) and c["end_ms"] > c["start_ms"])


def fitting_cues(cues: list[dict] | None) -> list[dict]:
    """Keep parser output in file order. Fit only playable dialogue, in stable time order."""
    return sorted((c for c in cues or () if _cue_ok(c)), key=lambda c: c["start_ms"])


_CUE_TOLERANCE_MS = 150
_MAX_LEAD_MS = 1000
_WIDE_LEAD_MS = 60_000  # a release may open with other logos: look this far when the words say next to nothing
_MAX_STARTS_PER_REF = 8


def _clock_alignment(speed, votes):
    """Use sorted (offset, reference time) votes to find a common subtitle lead-in."""
    if not votes:
        return 0, {}

    # Slide a 300 ms window over the offsets, counting each reference once.
    # Prefer the tighter group on a tie.
    counts = Counter()
    left = 0
    best = (0, 0)
    for delta, ref in votes:
        counts[ref] += 1
        while delta - votes[left][0] > 2 * _CUE_TOLERANCE_MS:
            old = votes[left][1]
            counts[old] -= 1
            if not counts[old]:
                del counts[old]
            left += 1
        low = votes[left][0]
        rank = (len(counts), -(delta - low))
        if rank > best:
            best = rank
            center = (low + delta) // 2

    def nearest(target):
        hits = {}
        lo = bisect.bisect_left(votes, (target - _CUE_TOLERANCE_MS,))
        hi = bisect.bisect_left(votes, (target + _CUE_TOLERANCE_MS + 1,))
        for delta, ref in votes[lo:hi]:
            choice = (abs(delta - target), delta)
            if ref not in hits or choice < hits[ref]:
                hits[ref] = choice
        return hits

    # Match again around the median so closely spaced lines keep their own cues.
    # If two references claim one cue, give it to the closest one.
    rough = nearest(center)
    shift = sorted(d for _, d in rough.values())[len(rough) // 2]
    aligned = {}
    for ref, (distance, delta) in nearest(shift).items():
        at = int(ref * speed) + delta
        choice = (distance, ref, delta)
        if at not in aligned or choice < aligned[at]:
            aligned[at] = choice
    return shift, {ref: delta for _, ref, delta in aligned.values()}


def _timing_fit(notes, cues, max_lead=_MAX_LEAD_MS):
    """Translated dialogue can keep the same cue boundaries. Require a clear, widely supported
    clock before changing speed or applying a small offset. Never infer speed from end credits."""
    anchors = [_dict(n.get("anchor")) for n in notes]
    refs = {line["cue_start_ms"] for a in anchors for line in [a, *_list(a.get("near"))]
            if isinstance(line, dict) and _cue_time(line.get("cue_start_ms"))}
    starts = sorted({c["start_ms"] for c in cues if c["text"].strip()})
    if len(refs) < 8 or len(starts) < 8:
        return None

    def score(speed):
        # The nearest cue before correcting the lead-in may belong to a different line.
        # Consider all plausible starts, but bound the work for unusually dense feeds.
        votes = []
        for ref in refs:
            base = int(ref * speed)
            lo = bisect.bisect_left(starts, base - max_lead)
            hi = bisect.bisect_right(starts, base + max_lead)
            if hi - lo <= _MAX_STARTS_PER_REF * (max_lead // _MAX_LEAD_MS):
                votes.extend((at - base, ref) for at in starts[lo:hi])
        votes.sort()

        shift, agreed = _clock_alignment(speed, votes)
        other = [(d, ref) for d, ref in votes if abs(d - shift) > _CUE_TOLERANCE_MS]
        _, rival = _clock_alignment(speed, other)
        return len(agreed), speed, shift, agreed, len(rival)

    best, runner_up, _ = sorted((score(speed) for speed in SPEEDS), key=lambda row: -row[0])
    count, speed, shift, agreed, rival = best
    if count < 8 or count * 4 < len(refs) * 3 or count < 2 * max(rival, runner_up[0]):
        return None
    primary = {a["cue_start_ms"] for a in anchors if _cue_time(a.get("cue_start_ms"))}
    spread = primary.intersection(agreed)
    if len(spread) < 3 or len(spread) * 4 < len(primary) * 3 or max(spread) - min(spread) < 120_000:
        return None
    if (max(spread) - min(spread)) * 5 < (max(primary) - min(primary)) * 4:
        return None  # a partial subtitle feed or a changed cut cannot establish the missing end
    # One chance match at the far end of an edit can pass the span test.
    # Check at least half the primary lines in each outer quarter when there
    # are enough to distinguish a changed scene from one missing line.
    ordered = sorted(primary)
    quarter = (len(ordered) + 3) // 4
    if quarter >= 3:
        for edge in (ordered[:quarter], ordered[-quarter:]):
            if sum(ref in agreed for ref in edge) * 2 < quarter:
                return None
    return speed, shift, agreed, count


def _nothing_cut(i, matched, offsets) -> bool:
    """Do the two matches before note i and the two after it share one shift? Then no time was lost between them:
    the scene is there and only its words are missing (a foreign language the subtitles leave untranslated)."""
    k = bisect.bisect_left(matched, i)
    near = [offsets[j] for j in matched[max(0, k - 2):k + 2]]
    return 2 <= k <= len(matched) - 2 and max(near) - min(near) <= AGREE_MS


def _strays(found, anywhere) -> set[int]:
    """Matches found only by looking through the whole copy that the matches around them don't bear out: a line
    said again elsewhere, or (while a stream arrives) an early copy of a line whose own scene is still to come."""
    order = sorted(found)
    usual = [i for i in order if i not in anywhere]
    out = set()
    for k, i in enumerate(order):
        if i not in anywhere or len(order) < 2:
            continue
        ref, at = found[i]
        # The next match on either side that isn't this same line has to run at about the same offset
        sides = [next((found[j] for j in side if found[j] != found[i]), None)
                 for side in (reversed(order[:k]), order[k + 1:])]
        if not any(abs((at - int(ref * sp)) - (a - int(r * sp))) <= WRONG_LINE_MS
                   for r, a in filter(None, sides) for sp in SPEEDS):
            out.add(i)
            continue
        # and most of the three ordinary matches on each side have to come in the same order in both
        p = bisect.bisect_left(usual, i)
        near = [found[j] for j in usual[max(0, p - 3):p + 3]]
        if 2 * sum((r - ref) * (a - at) < 0 and abs(a - at) > WRONG_LINE_MS for r, a in near) > len(near):
            out.add(i)
    return out


def _settled(notes, offsets, found, groups, speed) -> dict[int, int]:
    """Two releases break the same speech into subtitles differently, so a note's line can turn up as the second half
    of a cue, or behind another line in one: matched, but seconds from its words. A match on its own like that, while
    the lines beside it or the notes around it agree on another offset, takes theirs."""
    order = sorted(offsets)
    out = dict(offsets)

    def beside(i):
        seen, at_offset = set(), []
        for text, ref in _anchors(notes[i]):
            if ref in seen:
                continue
            seen.add(ref)
            base = int(ref * speed)
            for group in groups:
                at = base + offsets[i]
                hits = [start for start, line in group.candidates(text, at - BESIDE_MS, at + BESIDE_MS) if similar(text, line)]
                if hits:
                    if max(hits) - min(hits) <= AGREE_MS:
                        at_offset.append(min(hits) - base)
                    break
        return at_offset

    def around(i, side):
        near, seen = [], {found[i]}
        for j in side:  # two notes on one line are one piece of evidence
            if found[j] not in seen:
                seen.add(found[j])
                near.append(offsets[j])
                if len(near) == 3:
                    break
        return near

    for k, i in enumerate(order):
        own = offsets[i]
        lines = beside(i)
        if sum(abs(o - own) <= _CUE_TOLERANCE_MS for o in lines) >= 2:
            continue  # a line beside it says the same
        others = [o for o in lines if abs(o - own) > 2 * _CUE_TOLERANCE_MS]
        if len(others) >= 2 and max(others) - min(others) <= _CUE_TOLERANCE_MS:
            out[i] = (min(others) + max(others)) // 2
            continue
        before, after = around(i, reversed(order[:k])), around(i, order[k + 1:])
        near = sorted(before + after)
        if not near or any(abs(o - own) <= 2 * _CUE_TOLERANCE_MS for o in near):
            continue
        middle = near[len(near) // 2]
        agree = [sum(abs(o - middle) <= _CUE_TOLERANCE_MS for o in side) for side in (before, after)]
        if min(agree) >= 1 and sum(agree) >= 3:
            out[i] = middle
    return out


def _misplaced(placed: list[tuple[int, int, bool]]) -> set[int]:
    """Which of the placed notes can't be where the fit put them (SPEC 6.3 step 8). Each is (its time in the reference
    at this copy's speed, its time in this copy, placed by a line of its own), in note order.

    An incomplete subtitle file, or one of the film's second half only, misleads the fit in two ways: notes from before
    the copy's start pile up at 0, and a line said twice stands in for one the file no longer has."""
    out = {k for k, (ref, at, _) in enumerate(placed) if at <= 0 and ref - at >= BEFORE_START_MS}
    # On either side of a leap back that no ordinary cut makes, the larger part is the copy; but a copy that really
    # lacks a long stretch goes on after it, in order and with several notes at lines of their own.
    parts: list[list[int]] = []
    for k in (k for k in range(len(placed)) if k not in out):
        if parts and placed[k][1] - placed[k][0] - (placed[parts[-1][-1]][1] - placed[parts[-1][-1]][0]) >= -LONG_CUT_MS:
            parts[-1].append(k)
        else:
            parts.append([k])
    joined: list[list[int]] = []
    for part in parts:
        ends = [placed[k][1] for k in (joined[-1] if joined else []) if placed[k][2]][-3:]
        starts = [placed[k][1] for k in part if placed[k][2]][:3]
        if len(ends) == len(starts) == 3 and sorted(starts)[1] > sorted(ends)[1]:
            joined[-1] += part
        else:
            joined.append(part)
    main = max(joined, key=len, default=[])
    out.update(k for part in joined if part is not main for k in part)
    # What remains keeps the film's order: the longest run that does stays, and a note clearly on the wrong side of
    # the ones around it goes. Of runs of one length, the one whose shift changes least from note to note.
    ends_at: list[int] = []  # the lowest time a run of each length can end at
    by_length: list[list[int]] = []  # the notes that end one, in note order
    length = {}
    for k in main:
        n = length[k] = bisect.bisect_right(ends_at, placed[k][1])
        if n == len(ends_at):
            by_length.append([])
        ends_at[n:n + 1] = [placed[k][1]]
        by_length[n].append(k)

    def before_it(k: int) -> tuple[int, int | None]:
        """How much the shift changes to this note from the one before it in its run, and that one."""
        fits = [j for j in by_length[length[k] - 1] if j < k and placed[j][1] <= placed[k][1]] if length[k] else []
        return min(((abs(placed[k][1] - placed[k][0] - placed[j][1] + placed[j][0]), j) for j in fits), default=(0, None))
    run, k = set(), min(by_length[-1], key=lambda k: before_it(k)[0]) if by_length else None
    while k is not None:
        run.add(k)
        k = before_it(k)[1]
    before, waiting = None, []
    for k in main:
        if k not in run:
            if before is not None and placed[k][1] < before - ORDER_SLACK_MS:
                out.add(k)
            else:
                waiting.append(k)
            continue
        before = placed[k][1]
        out.update(j for j in waiting if placed[j][1] > before + ORDER_SLACK_MS)
        waiting = []
    return out


def sync(track: dict, cues: list[dict], edition: str | None = None,
         duration_ms: int | None = None, *, live: bool = False) -> tuple[dict, dict]:
    """Fit a compiled track to this copy using its own dialogue subtitles (from parse_srt).

    Returns (fitted track, stats). Notes whose scene may be missing from this copy are hidden, never
    shown on the wrong scene. When the dialogue says nothing (another language, say), a cut named by `edition` or
    picked out by `duration_ms` still moves the notes, as to_cut does. The input is not modified.
    """
    out = copy.deepcopy(track)
    notes = sorted((n for n in _list(out.get("notes")) if usable(n)), key=lambda n: (n["start_ms"], n["id"]))
    cues = fitting_cues(cues)
    groups = _candidates(cues)
    found: dict[int, tuple[int, int]] = {}  # note index -> (anchor time in the reference, time in this copy)
    absent: set[int] = set()  # notes with near lines, none of which this copy has: their scene was cut
    by_near: set[int] = set()  # notes matched by one of their near lines rather than their anchor
    short_hits = set()
    anywhere: set[int] = set()  # notes matched only by looking through the whole copy
    ambiguous = {}
    last = 0  # the latest match's offset (copy time minus reference time), in note order
    for i, n in enumerate(notes):
        a_text = _dict(n.get("anchor")).get("text")
        has_anchor = isinstance(a_text, str) and a_text != ""
        lines = _anchors(n)  # the anchor line, then the lines around it
        # Look where the reference has each line; if none is there, where the copy has been running so far; then
        # anywhere in the copy, for lines of 3 words or more. A copy that has lost more than the search window (a
        # theatrical cut of a long director's cut) still finds its lines.
        for shift in (0, last, None) if last else (0, None):
            kinds = []
            for j, (text, ref_ms) in enumerate(lines):
                if shift is None and len(_words(text)) < ANYWHERE_MIN_WORDS:
                    kinds.append("none")
                    continue
                kind, at = _match(text, None if shift is None else ref_ms + shift, groups)
                # With just one fact, a small fragment of a nearby sentence has no
                # independent evidence. Require most of that line or an exact split.
                if kind == "one" and len(notes) == 1 and (j > 0 or not has_anchor) and len(_words(text)) >= 6:
                    pos = bisect.bisect_left(cues, at, key=lambda c: c["start_ms"])
                    line = cues[pos]["text"]
                    if similar(text, line) and 3 * len(_words(line)) <= 2 * len(_words(text)):
                        kind, at = "many", None
                if kind == "many" and not found:
                    ambiguous.setdefault(i, []).append((text, ref_ms))
                kinds.append(kind)
                if kind == "one":
                    found[i] = (ref_ms, at)
                    if shift is None:
                        anywhere.add(i)
                    if len(_words(text)) < ANYWHERE_MIN_WORDS:
                        short_hits.add(i)
                    last = at - ref_ms
                    if j > 0 or not has_anchor:
                        by_near.add(i)
                    break
            if i in found or not all(k == "none" for k in kinds):
                break
        if len(lines) > 1 and i not in found and all(k == "none" for k in kinds):
            absent.add(i)

    # Speed: the candidate under which neighbouring matched lines jump least often (a jump is an added or
    # cut scene), then with the smallest overall spread. Without text matches, use only corroborated cue timings.
    def fit(speed):
        offs = [found[i][1] - int(found[i][0] * speed) for i in sorted(found)]
        jumps = sum(abs(a - b) > AGREE_MS for a, b in zip(offs, offs[1:]))
        return (jumps, max(offs) - min(offs), SPEEDS.index(speed))
    strays = _strays(found, anywhere)
    found = {i: hit for i, hit in found.items() if i not in strays}
    short_hits -= strays
    # A translation may preserve a name or number but none of the surrounding dialogue.
    # A couple of isolated hits cannot prove that nearly every other scene was cut.
    few = len(found) <= 2 and len(found) * 4 <= len(notes)
    # A third isolated name is no stronger than the first two. When only short
    # phrases survived translation, check the subtitle clock before guessing a cut.
    only_short = bool(found) and len(short_hits) == len(found)
    uncertain = short_hits | absent
    timing = _timing_fit(notes, cues) if cues and (few or uncertain) else None
    if cues and few and not timing:
        timing = _timing_fit(notes, cues, _WIDE_LEAD_MS)
    if found and timing:
        # Mixed-language copies can retain entire lines as well as names. Require
        # every long line to agree, unless there are only one or two and the clock has
        # LONG_ODDS times as many subtitles behind it. With substantial text evidence, also require
        # a distinct aligned subtitle for each uncertain scene before trusting it.
        scale, lead, aligned, _ = timing
        conflicts = {i for i, (ref, at) in found.items() if abs(at - int(ref * scale) - lead) > AGREE_MS}
        refs = [_dict(notes[i].get("anchor")).get("cue_start_ms") for i in uncertain]
        verified = all(_cue_time(ref) and ref in aligned for ref in refs)
        against = len(conflicts - short_hits)
        if against and (not few or against * LONG_ODDS > timing[3]):
            timing = None
        elif not few and (not (absent or conflicts) or not verified):
            timing = None
    if found and timing:
        found.clear()
    elif only_short and len(absent) * 2 >= len(notes):
        # Preserve a consistent group of short lines on a real alternate cut.
        # Otherwise unrelated names can hide the rest of a partial translation.
        if len(found) < 3 or min(fit(sp)[1] for sp in SPEEDS) > AGREE_MS:
            found.clear()
    if found and not timing:
        # Only the notes these cues reach say anything: a stream has the rest still to come.
        end = max(c["end_ms"] for c in cues)
        reached = {i for i, n in enumerate(notes) if n["start_ms"] <= end}
        if len(reached) >= ENOUGH_NOTES:
            # Another film's subtitles, or a translation, share a line or two by chance.
            if len(found) <= 2 and len(found) * 4 <= len(reached) and len(absent & reached) * 2 >= len(reached):
                found.clear()
            # Fewer cues than the track has lines there: forced subtitles, or signs. A line they
            # lack says nothing about the scene, and one or two they have are too few to go by.
            refs = {ms for n in notes for _, ms in _anchors(n) if cues[0]["start_ms"] <= ms <= end}
            if len(cues) < len(refs):
                absent.clear()
                if len(found) <= 2:
                    found.clear()
    speed = min(SPEEDS, key=fit) if found else timing[0] if timing else 1.0

    offsets = {i: at - int(ref * speed) for i, (ref, at) in found.items()}
    # A match that disagrees with both neighbours, while they agree with each other, found the wrong copy
    # of a repeated line ("Zihuatanejo."): drop it, and the note borrows its neighbours' shift instead.
    # Neighbours a couple of seconds apart still agree (releases drift): the match is wrong when it is further
    # from both than WRONG_LINE_MS and than WRONG_RATIO times their own gap. The first and last matches have a
    # neighbour on one side only; when a near line found them (weaker than the note's own line), they are checked
    # against the two next to them. An anchor found there is kept: the copy may add or cut a scene right after it.
    order = sorted(offsets)
    triples = list(zip(order[:-2], order[1:-1], order[2:]))
    if len(order) >= 3:
        triples += [(p, i, q) for p, i, q in ((order[1], order[0], order[2]), (order[-3], order[-1], order[-2]))
                    if i in by_near]

    def far(i, p, q):
        gap = max(WRONG_LINE_MS, WRONG_RATIO * abs(offsets[p] - offsets[q]))
        return abs(offsets[i] - offsets[p]) > gap and abs(offsets[i] - offsets[q]) > gap
    wrong = {i for p, i, q in triples if far(i, p, q)}
    offsets = _settled(notes, {i: o for i, o in offsets.items() if i not in wrong}, found, groups, speed)
    matched = sorted(offsets)
    if found and matched and not timing and not live:
        # Another film's subtitles share a "Get out of here!" or three. A few matches out of many notes say nothing
        # about the timing when they are all over the place, are one line, or are two that need another speed to agree.
        end = max(c["end_ms"] for c in cues)
        reached = sum(n["start_ms"] <= end for n in notes)
        lines = len({found[i] for i in matched})
        apart = max(offsets.values()) - min(offsets.values()) > WRONG_LINE_MS
        chance = reached >= ENOUGH_NOTES and (lines == 1 or (lines == 2 and speed != 1))
        if len(matched) <= 6 and len(matched) * 4 <= reached and (apart or chance):
            offsets, matched, speed = {}, [], 1.0
    uniform = bool(matched) and max(offsets.values()) - min(offsets.values()) <= AGREE_MS
    # Last resort for an otherwise unverified clock. Never override a good match,
    # infer a speed or lend this shift to an unrelated scene.
    if not found and not timing:
        for i, lines in ambiguous.items():
            shifts = []
            for text, ref in lines:
                at = _one_split_line(text, cues, groups[0])
                if at is not None and abs(at - ref) <= WINDOW_MS:
                    shifts.append(at - ref)
            if shifts and max(shifts) - min(shifts) <= AGREE_MS and notes[i]["start_ms"] + shifts[0] >= 0:
                offsets[i] = shifts[0]
    if cues and not offsets and not timing:
        cut = pick_cut(track, edition, duration_ms)
        if cut and cut["map"] is not None:
            return to_cut(track, edition, duration_ms)
    kept, hidden, placed = [], [], []
    for i, n in enumerate(notes):
        if i in offsets:
            shift, method = offsets[i], "anchor"
        elif matched and i in absent and not _nothing_cut(i, matched, offsets):
            # the copy has the scenes around it, but not a word of this one
            hidden.append(n["id"])
            continue
        elif matched:
            before = max((j for j in matched if j < i), default=None)
            after = min((j for j in matched if j > i), default=None)
            sides = [offsets[j] for j in (before, after) if j is not None]
            if len(sides) == 2 and abs(sides[0] - sides[1]) <= AGREE_MS:
                shift = (sides[0] + sides[1]) // 2
            elif len(sides) == 1 and uniform:
                shift = sides[0]
            else:  # the shift changes around this note: a scene was added or cut here
                hidden.append(n["id"])
                continue
            method = "neighbour"
        elif timing:
            _, shift, agreed, _ = timing
            ref = _dict(n.get("anchor")).get("cue_start_ms")
            if _int(ref, 0):
                shift = agreed.get(ref, shift)
            method = "timing"
        else:
            shift, method = 0, "scaled"
        ref = int(n["start_ms"] * speed)
        n["start_ms"] = max(0, ref + shift)
        n["duration_ms"] = max(1, int(n["duration_ms"] * speed))
        n["sync"] = {"method": method}
        kept.append(n)
        placed.append((ref, ref + shift, method == "anchor"))
    if matched and (gone := {kept[k]["id"] for k in _misplaced(placed)}):
        kept = [n for n in kept if n["id"] not in gone]
        gone.update(hidden)
        hidden = [n["id"] for n in notes if n["id"] in gone]
    out["notes"] = kept
    if cues:
        out["reference"] = dict(_dict(out.get("reference")), runtime_ms=max(c["end_ms"] for c in cues))
        out.pop("editions", None)  # its maps start from the reference's clock, which these times no longer are on
    stats = {"notes": len(kept), "anchored": len(offsets), "hidden": hidden, "speed": round(speed, 4)}
    if timing:
        stats["timing_matches"] = timing[3]
    return out, stats


# ---------------------------------------------------------------- other cuts, without dialogue (SPEC 6.7)

CUT_SLACK_BEFORE_MS = 900_000  # a copy runs up to 15 minutes past its last line (end credits)
CUT_SLACK_AFTER_MS = 60_000  # and never ends much before it
_CUT_FILLER = {"cut", "edition", "version", "the", "s"}


def cut_key(name) -> frozenset:
    """The words that name a cut: "Director's Cut", "Directors cut" and "director" all give {"director"}."""
    if not isinstance(name, str):
        return frozenset()
    out = set()
    for w in _words(name):
        if len(w) > 3 and w.endswith("s"):
            w = w[:-1]
        if w not in _CUT_FILLER:
            out.add(w)
    return frozenset(out)


def _cut_map_ok(m) -> bool:
    if not isinstance(m, list) or not m:
        return False
    end = 0
    for r in m:
        if not (isinstance(r, list) and len(r) == 3 and _int(r[0], 0) and _int(r[1], 0)
                and _int(r[2], -2**53)):
            return False
        a, b, s = r
        if a < end or b <= a or a + s < 0:
            return False
        end = b
    return True


def cuts(track: dict) -> list[dict]:
    """The cuts a track's notes can be moved to without dialogue: the reference first (map None), then each
    well-formed entry of `editions` (SPEC 3.1), as {"edition", "runtime_ms", "map"}."""
    ref = _dict(_dict(track).get("reference"))
    out = [{"edition": ref.get("edition") if isinstance(ref.get("edition"), str) else None,
            "runtime_ms": ref.get("runtime_ms") if _int(ref.get("runtime_ms"), 1) else None, "map": None}]
    for e in _list(_dict(track).get("editions")):
        if (isinstance(e, dict) and isinstance(e.get("edition"), str) and e["edition"] != ""
                and _int(e.get("runtime_ms"), 1) and _cut_map_ok(e.get("map"))):
            out.append({"edition": e["edition"], "runtime_ms": e["runtime_ms"], "map": e["map"]})
    return out


def pick_cut(track: dict, edition: str | None = None, duration_ms: int | None = None) -> dict | None:
    """Which cut a copy is (SPEC 6.7), from its edition name (e.g. Plex's "Director's Cut") or else its running
    time, or None when neither tells it apart."""
    found = cuts(track)
    key = cut_key(edition)
    if key:
        hits = [c for c in found if cut_key(c["edition"]) and (cut_key(c["edition"]) <= key or key <= cut_key(c["edition"]))]
        if len(hits) == 1:
            return hits[0]
    if _int(duration_ms, 1):
        hits = [c for c in found if c["runtime_ms"] is not None
                and duration_ms - CUT_SLACK_BEFORE_MS <= c["runtime_ms"] <= duration_ms + CUT_SLACK_AFTER_MS]
        if len(hits) == 1:
            return hits[0]
    return None


def to_cut(track: dict, edition: str | None = None, duration_ms: int | None = None) -> tuple[dict, dict]:
    """Move a track to the cut being played when there's no dialogue to fit with (SPEC 6.7).

    Returns (track, report): the report is SPEC 6.4's plus "edition", the cut's name (None when no other cut was
    chosen, and the track is returned as it is). Notes in scenes that cut doesn't have are hidden."""
    out = copy.deepcopy(track)
    cut = pick_cut(track, edition, duration_ms)
    if cut is None or cut["map"] is None:
        n = sum(1 for x in _list(out.get("notes")) if usable(x))
        return out, {"notes": n, "anchored": 0, "hidden": [], "speed": 1.0,
                     "edition": cut["edition"] if cut else None}
    notes = sorted((n for n in _list(out.get("notes")) if usable(n)), key=lambda n: (n["start_ms"], n["id"]))
    kept, hidden = [], []
    for n in notes:
        k = next((k for k, r in enumerate(cut["map"]) if r[0] <= n["start_ms"] < r[1]), None)
        if k is None:
            hidden.append(n["id"])
            continue
        # The note's scene ends where its range does, unless the next range carries straight on (same shift)
        end, shift = cut["map"][k][1], cut["map"][k][2]
        while k + 1 < len(cut["map"]) and cut["map"][k + 1][0] == end and cut["map"][k + 1][2] == shift:
            k += 1
            end = cut["map"][k][1]
        room = end - n["start_ms"]
        if room < min(n["duration_ms"], CUT_SHORT_MS):  # the scene changes before it could be read
            hidden.append(n["id"])
            continue
        n["start_ms"] += shift
        n["duration_ms"] = min(n["duration_ms"], room)
        n["sync"] = {"method": "edition"}
        kept.append(n)
    kept.sort(key=lambda n: (n["start_ms"], n["id"]))
    out["notes"] = kept
    out["reference"] = {"runtime_ms": cut["runtime_ms"], "edition": cut["edition"]}
    out.pop("editions", None)
    return out, {"notes": len(kept), "anchored": 0, "hidden": hidden, "speed": 1.0, "edition": cut["edition"]}


def merge_bundles(own: dict | None, community: dict | None, cues: list[dict] | None = None) -> dict | None:
    """Source "both": your own bundle (a factrack-server's) plus the community notes it doesn't have.

    Your notes and your ranking win; the community's master follows yours. When the two were timed on different
    copies, the community notes are first fitted to yours using your copy's dialogue (`cues`, from parse_srt);
    notes whose scene your copy lacks are left out, and without `cues` no community note is added, because its
    times would be wrong.
    """
    if own is None or community is None:
        return copy.deepcopy(own if own is not None else community)
    out = copy.deepcopy(own)
    have = {n["id"] for n in _list(out.get("notes")) if usable(n)}
    extra, seen = [], set()
    for n in _list(community.get("notes")):
        if usable(n) and n["id"] not in have and n["id"] not in seen:
            extra.append(copy.deepcopy(n))
            seen.add(n["id"])
    runtime = _runtime
    if extra and runtime(own) != runtime(community):
        if not any(_cue_ok(c) for c in cues or ()):
            extra = []
        else:
            before = {n["id"]: n["start_ms"] for n in extra}
            fitted, stats = sync(dict(community, notes=extra), cues)
            # Another fit reads these anchors. Move every line onto the same clock as the
            # note, including when matching words (rather than timestamps) identified the speed.
            scale = min(SPEEDS, key=lambda sp: abs(sp - stats["speed"]))
            extra = []
            for n in fitted["notes"]:
                n.pop("sync", None)
                moved = n["start_ms"] - int(before[n["id"]] * scale)
                a = n.get("anchor") if isinstance(n.get("anchor"), dict) else {}
                near = a.get("near") if isinstance(a.get("near"), list) else []
                for line in [a, *near]:
                    if isinstance(line, dict) and _int(line.get("cue_start_ms"), -2**53):
                        at = line["cue_start_ms"]
                        line["cue_start_ms"] = max(0, (int(at * scale) if scale != 1 and _cue_time(at) else at) + moved)
                extra.append(n)
    out["notes"] = _list(out.get("notes")) + extra
    ids = {n["id"] for n in out["notes"] if usable(n)}
    mine = []
    for i in _list(out.get("official")):
        if isinstance(i, str) and i in ids and i not in mine:
            mine.append(i)
    out["official"] = mine + [i for i in dict.fromkeys(x for x in _list(community.get("official")) if isinstance(x, str))
                              if i in ids and i not in mine]
    return out


def merge_all(bundles: list, cues: list[dict] | None = None) -> dict | None:
    """Several note repositories' bundles for one title, in the viewer's order, merged into one.

    Each adds the notes the ones before it don't have (the first to have a note id wins) and its ranking follows
    theirs. When they were timed on different copies and `cues` (this copy's dialogue) is given, every bundle is
    fitted to this copy first, so the result is timed on it; notes whose scene this copy lacks are left out.
    Without `cues`, only bundles timed on the same copy as the first one add notes.
    """
    bundles = [b for b in bundles if b]
    if not bundles:
        return None
    runtime = _runtime
    cues = fitting_cues(cues)
    if all(runtime(b) == runtime(bundles[0]) for b in bundles) or not cues:
        merged = copy.deepcopy(bundles[0])
        for b in bundles[1:]:
            merged = merge_bundles(merged, b, cues)
        return merged
    base = {k: copy.deepcopy(v) for k, v in bundles[0].items() if k not in ("notes", "official", "rejected", "editions")}
    base.update(notes=[], official=[], reference=dict(_dict(bundles[0].get("reference")),
                                                      runtime_ms=max(c["end_ms"] for c in cues)))
    merged = base
    for b in bundles:
        merged = merge_bundles(merged, b, cues)
    return merged if merged["notes"] else copy.deepcopy(bundles[0])


# ---------------------------------------------------------------- subtitles in and out

# Whitespace exactly as JavaScript's \s, so every library trims and collapses the same characters.
WS = "\t\n\x0b\x0c\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_WS_RUN = re.compile(f"[{WS}]+")
_WS_ALL = "".join(chr(i) for i in range(0x10000) if _WS_RUN.fullmatch(chr(i)))
_BLOCKS = re.compile(f"\\r?\\n[{WS}]*\\r?\\n")


def _trim(s: str) -> str:
    return s.strip(_WS_ALL)


_TIME = re.compile(r"(?:(\d{1,7}):)?(\d{2}):(\d{2})[,.](\d{1,3})")  # WebVTT may leave out the hours
# A tag that is never closed is read to the end of its line once, not again from every "<" after it: a long line of them
# took the square of its length.
_TAGS = re.compile(r"<[^>]+(>|\Z)|\{\\[^}]*(\}|\Z)")
_ANGLE, _CURLY = re.compile(r"<[^>]+(>|\Z)"), re.compile(r"\{\\[^}]*(\}|\Z)")


def _untag(line: str) -> str:
    """The line without its closed <...> and {\\...} tags."""
    def one(m):
        if m[1] or m[2]:
            return ""
        other = _CURLY if m[0][0] == "<" else _ANGLE  # nothing after it closes this kind, but the other kind may close
        return other.sub(lambda k: "" if k[1] else k[0], m[0])
    return _TAGS.sub(one, line)


_ENTITY = re.compile(r"&(amp|lt|gt|quot|apos|nbsp|lrm|rlm);|&#([0-9]+);|&#[xX]([0-9a-fA-F]+);")
_NAMED = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": "\u00a0", "lrm": "\u200e", "rlm": "\u200f"}


def _entity(m) -> str:
    if m[1]:
        return _NAMED[m[1]]
    digits = (m[2] or m[3]).lstrip("0")
    cp = int(digits or "0", 10 if m[2] else 16) if len(digits) < 8 else 0  # (Python refuses to read very long numbers)
    return chr(cp) if 0 < cp <= 0x10FFFF and not 0xD800 <= cp <= 0xDFFF else m[0]


_TS_MAP = re.compile(r"^X-TIMESTAMP-MAP=(.*)$")
TS_ZERO = 900_000  # the MPEG-TS time (90 kHz) of the copy's start in HLS streams, Plex's included


def _ts_shift(header: str, ts_zero: int) -> int:
    """SPEC 6.1: the shift an HLS WebVTT segment's X-TIMESTAMP-MAP header gives its cue times."""
    for ln in re.split(r"\r?\n", header):
        m = _TS_MAP.match(_trim(ln))
        if not m:
            continue
        local = mpegts = None
        for part in m[1].split(","):
            k, _, v = part.partition(":")
            k, v = _trim(k), _trim(v)
            if k == "LOCAL" and (t := _TIME.fullmatch(v)):
                local = ((int(t[1] or 0) * 60 + int(t[2])) * 60 + int(t[3])) * 1000 + int(t[4].ljust(3, "0"))
            elif k == "MPEGTS" and re.fullmatch(r"\d{1,18}", v):
                mpegts = int(v)
        if local is not None and mpegts is not None:
            return (mpegts - ts_zero) // 90 - local
    return 0


def _timing(line: str) -> bool:
    if "-->" not in line:
        return False
    a, b = line.split("-->", 1)
    return bool(_TIME.search(a) and _TIME.search(b))


def _pieces(blocks: list[str]) -> list[list[str]]:
    """Each block's non-empty lines; a block holding a second timing line (a file missing the blank line between
    two cues) is cut there, and a cue number on the line before it goes with the new cue (SPEC 6.1)."""
    out = []
    for block in blocks:
        cur: list[str] = []
        seen = False
        for ln in re.split(r"\r?\n", block):
            if not _trim(ln):
                continue
            if seen and _timing(ln):
                nxt = [cur.pop()] if len(cur) > 1 and _trim(cur[-1]).isdigit() else []
                out.append(cur)
                cur = nxt
            seen = seen or _timing(ln)
            cur.append(ln)
        out.append(cur)
    return out


def parse_srt(text: str, ts_zero: int = TS_ZERO) -> list[dict]:
    """A copy's dialogue subtitles, SubRip or WebVTT, as [{start_ms, end_ms, text, lines}], tags removed.

    An HLS WebVTT segment's X-TIMESTAMP-MAP header is applied, taking `ts_zero` as the MPEG-TS time of the
    copy's start (SPEC 6.1)."""
    cues = []
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", "replace")
    if not isinstance(text, str):
        return cues
    text = text[1:] if text.startswith("\ufeff") else text
    vtt = text.startswith("WEBVTT")
    blocks = _BLOCKS.split(_trim(text))
    shift = _ts_shift(blocks[0], ts_zero) if vtt else 0
    for lines in _pieces(blocks):
        t = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if t is None:
            continue
        times = [_TIME.search(x) for x in lines[t].split("-->", 1)]
        if not all(times) or any(len(m[1] or "") > 6 for m in times):
            continue  # not a time, or an hours figure no video has (and longer than a number may be read)
        start, end = (((int(m[1] or 0) * 60 + int(m[2])) * 60 + int(m[3])) * 1000 + int(m[4].ljust(3, "0"))
                      for m in times)
        body = [_untag(ln) for ln in lines[t + 1:]]
        body = [x for x in (_trim(_ENTITY.sub(_entity, b) if vtt else b) for b in body) if x]
        if body:
            cues.append({"start_ms": max(0, start + shift), "end_ms": max(0, end + shift), "text": " ".join(body),
                         "lines": body})
    return cues


DEFAULT_PREFIX = "ⓘ "
# SPEC 5: an AI-written note no person has checked carries this label wherever it's shown, and the warning near its
# proof. Apps may translate both for the viewer's language. Reviewed notes and notes people wrote never carry them.
UNCHECKED_LABEL = "AI, not checked"
UNCHECKED_WARNING = "Written by AI and not yet checked by a person, so it may not be accurate. Check its proof."


def unchecked(note: dict) -> bool:
    """SPEC 5: written by AI (origin "ai", or absent) and not reviewed (anything but the JSON value true)."""
    origin = note.get("origin") if isinstance(note, dict) else None
    return (origin if isinstance(origin, str) else "ai") != "human" and note.get("reviewed") is not True
LINE_WIDTH = 42
LINES_PER_PAGE = 2
MIN_WIDTH = 21  # the narrowest width a note is re-wrapped at to fill its pages evenly (SPEC 8.1 step 4)
NBSP = "\u00a0"  # the unchecked label's spaces, so a line never breaks inside it (SPEC 8.1 step 2)
CUT_SHORT_MS = 2000  # a note the next one cuts shorter than this is left out of subtitles (SPEC 8.1 step 5)


def fmt(ms: int) -> str:
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def clean(text: str) -> str:
    return _trim(_WS_RUN.sub(" ", text))


# Characters subtitle players read as markup (<i>, <font>, {\an8}) are shown as lookalikes instead, so a note's
# text is always shown as written and can never restyle or move the subtitles.
_PLAIN = str.maketrans({"<": "\u2039", ">": "\u203a", "{": "(", "}": ")"})


def plain(text: str) -> str:
    return text.translate(_PLAIN)


# Control characters that aren't whitespace: a stray NUL can make a player read the whole file as another encoding
_CONTROLS = re.compile("[\x00-\x08\x0e-\x1f\x7f-\x9f]")


def no_controls(text: str) -> str:
    """The text without control characters other than whitespace (SPEC 8.1 step 2)."""
    return _CONTROLS.sub("", text)


# A line may not start with closing punctuation, or end with opening punctuation (kinsoku shori).
NO_START = set("、。，．・：；？！ー）」』】〕〉》〙〗｝］〟’”ゝゞヽヾぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ")
NO_END = set("（「『【〔〈《〘〖｛［〝‘“")


# Also two columns on screen, but written with spaces between words, so lines break only at spaces: Hangul, and
# emoji (SPEC 2, double-width characters).
DOUBLE = ((0x1100, 0x115F), (0xA960, 0xA97F), (0xAC00, 0xD7A3), (0x1F300, 0x1F64F), (0x1F680, 0x1F6FF),
          (0x1F900, 0x1F9FF), (0x1FA70, 0x1FAFF))


@functools.lru_cache(maxsize=4096)
def is_double(ch: str) -> bool:
    o = ord(ch)
    return o >= 0x1100 and (is_wide(ch) or any(a <= o <= b for a, b in DOUBLE))


def columns(text: str) -> int:
    """How wide a line is: double-width characters (Chinese, Japanese, Korean, emoji) count two, others one."""
    if text.isascii() or max(text) < "\u1100":  # nothing double-width: most lines, and wrapping asks this most
        return len(text)
    return sum(2 if is_double(c) else 1 for c in text)


def _units(text: str) -> list[tuple[str, str]]:
    """(separator, piece) pairs a line may break between. Words are split at spaces; a word with wide
    characters may also break before or after each of them, except where kinsoku forbids."""
    if text.isascii() or max(text) < "\u2e80":  # nothing wide: only spaces part it
        return [(" ", word) for word in text.split(" ")]
    out = []
    for word in text.split(" "):
        piece, sep = "", " "
        for ch in word:
            prev = piece[-1] if piece else ""
            if piece and (is_wide(ch) or is_wide(prev)) and ch not in NO_START and prev not in NO_END \
                    and NBSP not in (ch, prev):  # never beside a no-break space
                out.append((sep, piece))
                piece, sep = "", ""
            piece += ch
        out.append((sep, piece))
    return out


def wrap(text: str, width: int = LINE_WIDTH) -> list[str]:
    lines: list[str] = []
    line = ""
    for sep, piece in _units(text):
        if not line:
            line = piece
        elif columns(line) + columns(sep) + columns(piece) <= width:
            line += sep + piece
        else:
            lines.append(line)
            line = piece
    if line:
        lines.append(line)
    return lines


def pages(text: str) -> list[list[str]]:
    lines = wrap(text)
    if len(lines) <= 1:
        return [lines] if lines else [[""]]
    target = 2 * -(-len(lines) // LINES_PER_PAGE)
    best = lines
    for width in range(LINE_WIDTH, MIN_WIDTH - 1, -1):  # never narrower: one very long word can't squeeze the rest
        cand = wrap(text, width)
        if len(cand) == target:
            best = cand
            break
        if len(cand) > target:
            break
        best = cand  # no even wrap yet: the narrowest with as many lines balances them, so no lone last word
    return [best[i: i + LINES_PER_PAGE] for i in range(0, len(best), LINES_PER_PAGE)]


def split_duration(start: int, duration: int, page_list: list[list[str]]) -> list[tuple[int, int]]:
    sizes = [sum(len(x) for x in p) for p in page_list]
    total = sum(sizes) or 1
    spans, acc = [], 0
    for i, size in enumerate(sizes):
        s = start + (duration * acc) // total
        acc += size
        e = start + duration if i == len(sizes) - 1 else start + (duration * acc) // total
        spans.append((s, e))
    return spans


def _note_pages(track: dict, prefix: str, label: str = UNCHECKED_LABEL) -> list[tuple[int, int, list[str]]]:
    out = []
    notes = sorted([n for n in _list((track or {}).get("notes")) if usable(n)], key=lambda n: (n["start_ms"], n["id"]))
    for k, note in enumerate(notes):
        # A note ends where the next one starts (a copy that cut a scene can bring two notes closer than they last).
        duration = note["duration_ms"] if k + 1 == len(notes) else \
            min(note["duration_ms"], notes[k + 1]["start_ms"] - note["start_ms"])
        if duration < min(note["duration_ms"], CUT_SHORT_MS):  # cut too short to read: the next note takes over
            continue
        body = plain(clean(no_controls(note["text"])))
        # A prefix that ends in a space is joined to the first word by a no-break space (written as a space), so it
        # never sits alone at the end of a line
        lead = clean(prefix) if _trim(prefix) else ""
        join = NBSP if lead and body and not _trim(prefix[-1]) else ""
        text = lead + join + body
        kept = plain(clean(no_controls(label)))
        if unchecked(note) and kept:  # SPEC 8.1 step 2: say it's unchecked AI, in the subtitle itself
            text = _trim(text + " (" + kept.replace(" ", NBSP) + ")")  # never split across two lines
        pl = pages(text)
        if join:
            pl[0][0] = pl[0][0].replace(NBSP, " ", 1)
        for (s, e), page in zip(split_duration(note["start_ms"], duration, pl), pl):
            if e > s:  # a page with no time on screen (a note only a few milliseconds long) is left out
                out.append((s, e, page))
    return out


def to_srt(track: dict, prefix: str = DEFAULT_PREFIX, position_top: bool = False,
           unchecked_label: str = UNCHECKED_LABEL) -> str:
    """The track as an .srt file, exactly per the spec. unchecked_label: UNCHECKED_LABEL in the track's language."""
    out = []
    for i, (s, e, page) in enumerate(_note_pages(track, prefix, unchecked_label), 1):
        body = "\n".join(page)
        if position_top:
            body = "{\\an8}" + body
        out.append(f"{i}\n{fmt(s)} --> {fmt(e)}\n{body}\n")
    return "\n".join(out)


parse_vtt = parse_srt  # reads WebVTT too


class Session:
    """A track fitted to this copy as its dialogue arrives (SPEC 6.5). open_session fetches one for what's playing.

    Feed the copy's dialogue whenever you have it, a whole file or one HLS WebVTT segment at a time, with
    add_subtitles or add_cues; each call fits again on all the dialogue so far. `track` is the track to show now:
    the fitted notes up to the end of the dialogue received (later ones wait for theirs), or with no dialogue yet
    the track as fetched (`fitted` is False). `stats` is the last fit's report (SPEC 6.4)."""

    def __init__(self, track: dict | None, ts_zero: int = TS_ZERO, refetch=None, edition: str | None = None,
                 duration_ms: int | None = None):
        self.unfitted = track
        self.ts_zero = ts_zero
        self.edition, self.duration_ms = edition, duration_ms  # the copy's cut, used until its dialogue says more
        self._refetch = refetch
        self.cues: list[dict] = []
        self._fit()

    def add_subtitles(self, text: str) -> "Session":
        """SubRip or WebVTT text: a whole file, or one HLS segment (its X-TIMESTAMP-MAP is applied)."""
        return self.add_cues(parse_srt(text, self.ts_zero))

    def add_cues(self, cues: list[dict]) -> "Session":
        seen = {(c["start_ms"], c["end_ms"], c["text"]) for c in self.cues}
        for c in cues:  # HLS repeats a cue in every segment it spans
            if not _cue_ok(c):
                continue  # pre-roll can be wholly clipped to zero by a timestamp map
            k = (c["start_ms"], c["end_ms"], c["text"])
            if k not in seen:
                seen.add(k)
                self.cues.append(c)
        self.cues.sort(key=lambda c: (c["start_ms"], c["end_ms"]))
        self._fit()
        return self

    def change(self, set: str | None = None, level: str | None = None, lang: str | None = None,
               categories=None, spoilers: bool | None = None) -> "Session":
        """Another set, level, language, categories ([] for every kind) or spoilers choice: fetched again, then
        fitted on the dialogue so far. Anything left out stays as it was."""
        if self._refetch is None:
            raise ValueError("this session wasn't opened with open_session, so it can't fetch another track")
        self.unfitted = self._refetch({k: v for k, v in (("set", set), ("level", level), ("lang", lang),
                                                         ("categories", categories), ("spoilers", spoilers))
                                       if v is not None and v != ""})
        self._fit()
        return self

    def _fit(self) -> None:
        if self.unfitted is None or not self.cues:
            shown = self.unfitted
            if shown is not None and (self.edition or self.duration_ms):
                shown = to_cut(shown, self.edition, self.duration_ms)[0]
            self.track, self.fitted, self.stats = copy.deepcopy(shown), False, None
            return
        track, self.stats = sync(self.unfitted, self.cues, self.edition, self.duration_ms, live=True)
        end = max(c["end_ms"] for c in self.cues)
        track["notes"] = [n for n in track["notes"] if n["start_ms"] <= end]
        self.track, self.fitted = track, True


def open_session(imdb: str, season: int | None = None, episode: int | None = None, ts_zero: int = TS_ZERO,
                 **options) -> Session:
    """Fetch the track for what's playing (options as for fetch_track: source, server, set, level, lang,
    categories, spoilers, base, extra, and the copy's edition or duration_ms) and return a Session to feed this
    copy's dialogue to."""
    options.pop("cues", None)
    edition, duration_ms = options.pop("edition", None), options.pop("duration_ms", None)
    pick = {k: options.pop(k) for k in ("set", "level", "lang", "categories", "spoilers") if k in options}

    def refetch(change: dict) -> dict | None:
        pick.update(change)
        return fetch_track(imdb, season, episode, **options, **pick)
    return Session(refetch({}), ts_zero, refetch, edition, duration_ms)


def fmt_vtt(ms: int) -> str:
    return fmt(ms).replace(",", ".")


def to_vtt(track: dict, prefix: str = DEFAULT_PREFIX, position_top: bool = False,
           unchecked_label: str = UNCHECKED_LABEL) -> str:
    """The track as a WebVTT file (SPEC 8.4): the same cues as to_srt."""
    out = ["WEBVTT\n"]
    for i, (s, e, page) in enumerate(_note_pages(track, prefix, unchecked_label), 1):
        body = "\n".join(x.replace("&", "&amp;") for x in page)
        out.append(f"{i}\n{fmt_vtt(s)} --> {fmt_vtt(e)}{' line:0' if position_top else ''}\n{body}\n")
    return "\n".join(out)


def to_combined_srt(track: dict, dialogue: list[dict], prefix: str = DEFAULT_PREFIX, italic: bool = True,
                    unchecked_label: str = UNCHECKED_LABEL) -> str:
    """One track with the copy's dialogue (from parse_srt) and the trivia together, never overlapping."""
    events = [(s, e, "t", lines) for s, e, lines in _note_pages(track, prefix, unchecked_label)]
    events += [(c["start_ms"], c["end_ms"], "d", c.get("lines") or [c["text"]]) for c in dialogue or []
               if _cue_ok(c)]
    # Visit each boundary once. Keep the original file order when dialogue overlaps,
    # even for cues supplied out of time order. An end at t precedes a start at t.
    edges = sorted((t, opening, i) for i, (s, e, _, _) in enumerate(events) if s < e
                   for t, opening in ((s, True), (e, False)))
    visible = set()
    slices: list[list] = []
    for j, (a, opening, i) in enumerate(edges):
        if opening:
            visible.add(i)
        else:
            visible.discard(i)
        if not visible or j + 1 == len(edges):
            continue
        b = edges[j + 1][0]
        if b == a:
            continue
        active = [events[k] for k in sorted(visible)]
        t_lines = [x for ev in active if ev[2] == "t" for x in ev[3]]
        d_lines = [x for ev in active if ev[2] == "d" for x in ev[3]]
        if italic:
            t_lines = [f"<i>{x}</i>" for x in t_lines]
        body = "\n".join(d_lines + t_lines)  # the trivia last, at the bottom: it stays put while dialogue comes and goes
        if slices and slices[-1][1] == a and slices[-1][2] == body:
            slices[-1][1] = b
        else:
            slices.append([a, b, body])
    return "\n".join(f"{i}\n{fmt(a)} --> {fmt(b)}\n{body}\n" for i, (a, b, body) in enumerate(slices, 1))


# ---------- Identifying a video file (SPEC Appendix D) ----------

VIDEO_EXTENSIONS = ("3gp", "avi", "divx", "flv", "iso", "m2ts", "m4v", "mkv", "mov", "mp4", "mpeg", "mpg", "mts",
                    "ogm", "ogv", "ts", "vob", "webm", "wmv")
_TAG = re.compile(r"[\[{](imdb|tmdb|tvdb)(?:id)?[-=](tt\d{7,9}|\d{1,12})[\]}]", re.I)
_BARE_IMDB = re.compile(r"(?<![a-z0-9])(tt\d{7,9})(?![a-z0-9])", re.I)
_SXXEXX = re.compile(r"(?<![a-z0-9])s(\d{1,3})[ ._-]?e(\d{1,4})", re.I)
_NXNN = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?![a-z0-9])", re.I)
_DATED = re.compile(r"(?<![a-z0-9])(?:18[89][0-9]|19[0-9][0-9]|20[0-9][0-9])([ ._-])(?:0[1-9]|1[0-2])\1"
                    r"(?:0[1-9]|[12][0-9]|3[01])(?![a-z0-9])", re.I)
_NUMBERED = re.compile(r" - ([0-9]{2,4})(?:v[0-9])?(?=$| *[\[(]| +- )", re.I)
_GROUP = re.compile(r"^(?:\s*\[[^\]]*\])+")
_SEASON_DIR = re.compile(r"(season|series|staffel|saison|temporada)[ ._-]*\d{1,4}|specials|s\d{1,3}", re.I)
_YEAR = re.compile(r"(?<![0-9])(18[89][0-9]|19[0-9][0-9]|20[0-9][0-9])(?![0-9]|x[0-9])", re.I)
_RELEASE = re.compile(r"(?<![a-z0-9])(2160p|1080p|1080i|720p|576p|480p|4k|uhd|bluray|blu-ray|bdrip|brrip|bdremux|"
                      r"web-dl|webdl|webrip|hdtv|dvdrip|dvd|remux|x264|x265|h264|h265|h\.264|h\.265|hevc|avc|hdr|"
                      r"hdr10|dv|proper|repack|extended|unrated|imax)(?![a-z0-9])", re.I)
_EXT = re.compile(r"\.[a-z0-9]{2,5}$", re.I)
_NFO_UNIQUE = re.compile(r"<uniqueid\b[^>]*\btype\s*=\s*[\"'](imdb|tmdb|tvdb)[\"'][^>]*>\s*([^<\s]+)\s*</uniqueid>", re.I)
_NFO_ID = re.compile(r"<(imdb|tmdb|tvdb)id>\s*([^<\s]+)\s*<", re.I)
_NFO_TMDB_URL = re.compile(r"themoviedb\.org/(?:movie|tv)/(\d{1,12})", re.I)
_NFO_NUM = {k: re.compile(rf"<{k}>\s*(\d{{1,4}})\s*</{k}>", re.I) for k in ("season", "episode")}
_ID_OK = {"imdb": re.compile(r"tt\d{7,9}"), "tmdb": re.compile(r"[1-9]\d{0,11}"), "tvdb": re.compile(r"[1-9]\d{0,11}")}


def _add_id(ids: dict, kind: str, value: str) -> None:
    kind, value = kind.lower(), value.strip()
    if kind == "imdb":
        value = value.lower()
    if kind not in ids and _ID_OK[kind].fullmatch(value):
        ids[kind] = value if kind == "imdb" else int(value)


def _tag_ids(text: str) -> dict:
    ids: dict = {}
    for m in _TAG.finditer(text):
        _add_id(ids, m.group(1), m.group(2))
    if "imdb" not in ids:
        m = _BARE_IMDB.search(text)
        if m:
            _add_id(ids, "imdb", m.group(1))
    return ids


def _nfo_ids(nfo: str | None) -> dict:
    ids: dict = {}
    if not nfo:
        return ids
    for m in _NFO_UNIQUE.finditer(nfo):
        _add_id(ids, m.group(1), m.group(2))
    for m in _NFO_ID.finditer(nfo):
        _add_id(ids, m.group(1), m.group(2))
    if "imdb" not in ids:
        m = _BARE_IMDB.search(nfo)
        if m:
            _add_id(ids, "imdb", m.group(1))
    if "tmdb" not in ids:
        m = _NFO_TMDB_URL.search(nfo)
        if m:
            _add_id(ids, "tmdb", m.group(1))
    return ids


def _clean_name(s: str) -> str:
    s = _TAG.sub(" ", s)
    s = s.replace("_", " ") if " " in s else re.sub(r"[._]", " ", s)
    return s


_PAIRS = {"(": ")", "[": "]", "{": "}"}
_JUNK = " \t\n\r\f\v-[](){}.,"


def _tidy(s: str) -> str:
    """Spaces, dashes, dots, commas and brackets trimmed from both ends, except a bracket that is part of the name:
    "The Office (US)" and "(500) Days of Summer" keep theirs (SPEC Appendix D)."""
    s = re.sub(r"[ \t]+", " ", s).strip()
    while s and s[-1] in _JUNK:
        opener = next((o for o, c in _PAIRS.items() if c == s[-1]), None)
        if opener and s.count(opener) >= s.count(s[-1]):
            break  # a closing bracket that closes one earlier on
        s = s[:-1]
    while s and s[0] in _JUNK:
        if s[0] in _PAIRS and s.count(_PAIRS[s[0]]) >= s.count(s[0]):
            break  # an opening bracket that is closed later on
        s = s[1:]
    return s


def _title_year(name: str) -> tuple[str, int | None]:
    s = _clean_name(name)
    years = [m for m in _YEAR.finditer(s) if _tidy(s[:m.start()])]
    if years:
        m = years[-1]
        return _tidy(s[:m.start()]), int(m.group(1))
    r = _RELEASE.search(s)
    return _tidy(s[:r.start()] if r else s), None


def identify(path: str, nfo: str | None = None, show_nfo: str | None = None) -> dict:
    """What a video file is, from its path (SPEC Appendix D): {kind, key, ids, title, year, season, episode, by}.
    nfo is the text of the .nfo file beside the video, show_nfo of tvshow.nfo in the show's folder. key is the
    title path (SPEC 9.1) when the ids say it, else None: then search for title and year, or ask the viewer."""
    parts = [p for p in re.split(r"[\\/]", path or "") if p]
    file = parts[-1] if parts else ""
    stem = _EXT.sub("", file)
    folders = parts[:-1][::-1]  # nearest first
    m = _SXXEXX.search(stem) or _NXNN.search(stem)
    season = episode = None
    if m:
        season, episode = int(m.group(1)), int(m.group(2))
    elif nfo and re.search(r"<episodedetails\b", nfo, re.I):
        s, e = _NFO_NUM["season"].search(nfo), _NFO_NUM["episode"].search(nfo)
        season, episode = (int(s.group(1)) if s else None), (int(e.group(1)) if e else None)
    in_season = bool(folders) and bool(_SEASON_DIR.fullmatch(_tidy(folders[0])))
    if not m:  # a show named by date, or by a number with no season: an episode, though which one isn't known
        m = next((d for d in _DATED.finditer(stem) if in_season or _tidy(_clean_name(stem[:d.start()]))), None)
        if not m:
            n = _NUMBERED.search(stem)
            if (n and not _YEAR.fullmatch(n.group(1)) and not _YEAR.search(stem[n.end():])
                    and _tidy(_clean_name(_GROUP.sub("", stem[:n.start()])))
                    and (len(n.group(1)) > 2 or in_season or show_nfo or _GROUP.match(stem))):
                m = n
                if season is None and episode is None:
                    episode = int(n.group(1))
    kind = "episode" if m or in_season or (nfo and re.search(r"<episodedetails\b", nfo, re.I)) else "movie"
    ids: dict = {}
    by = "name"
    if kind == "movie":
        for text in [stem] + folders[:1]:
            ids = _tag_ids(text)
            if ids:
                break
        if ids:
            by = "tag"
        else:
            ids = _nfo_ids(nfo)
            by = "nfo" if ids else "name"
        title, year = _title_year(stem)
        if (year is None or not title) and folders:
            ft, fy = _title_year(folders[0])
            if ft and (fy is not None or not title):
                title, year = ft, fy
        key = (f"movies/{ids['imdb']}" if "imdb" in ids else f"movies/tmdb-{ids['tmdb']}" if "tmdb" in ids else None)
    else:
        show_dir = folders[1] if in_season and len(folders) > 1 else folders[0] if folders and not in_season else ""
        for text in folders[:2]:
            ids = _tag_ids(text)
            if ids:
                break
        if ids:
            by = "tag"
        else:
            ids = _nfo_ids(show_nfo)
            by = "nfo" if ids else "name"
        before = _tidy(_clean_name(_GROUP.sub("", stem[:m.start()]) if m.re is _NUMBERED else stem[:m.start()])) if m else ""
        title, year = _title_year(before) if before else ("", None)
        if not title and show_dir:
            title, year = _title_year(show_dir)
        show = (ids.get("imdb") or (f"tmdb-{ids['tmdb']}" if "tmdb" in ids else None)
                or (f"tvdb-{ids['tvdb']}" if "tvdb" in ids else None))
        key = f"tv/{show}/s{season:02}e{episode:02}" if show and season is not None and episode is not None else None
        if key is None and by != "name" and show is None:
            by = "name"
    return {"kind": kind, "key": key, "ids": ids, "title": title, "year": year, "season": season,
            "episode": episode, "by": by}


HASH_CHUNK = 65536
_MASK64 = (1 << 64) - 1


def hash_parts(size: int, head: bytes, tail: bytes) -> str:
    """The OpenSubtitles hash (SPEC Appendix D): the file's size plus every little-endian 64-bit word of its
    first and last 64 KiB (head and tail; a short last word is padded with zeros), modulo 2^64, as 16 hex digits."""
    h = size & _MASK64
    for chunk in (head, tail):
        padded = chunk + b"\0" * (-len(chunk) % 8)
        for i in range(0, len(padded), 8):
            h = (h + int.from_bytes(padded[i:i + 8], "little")) & _MASK64
    return f"{h:016x}"


def file_hash(path) -> tuple[str, int]:
    """(hash, size) of a file on disk."""
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        n = min(HASH_CHUNK, size)
        f.seek(0)
        head = f.read(n)
        f.seek(size - n)
        tail = f.read(n)
    return hash_parts(size, head, tail), size


# ---- Quality tiers (SPEC 3.8) ---------------------------------------------------------------------------------
# A Grader (the repository's build, or a server publishing a repository that has none) works out each title's tier
# per language. Apps only read it: from the index's `quality`, or {path}/quality.json for what's missing.

TIERS = ("bronze", "silver", "gold", "platinum")
TIER_NAMES = {"bronze": "Bronze", "silver": "Silver", "gold": "Gold", "platinum": "Platinum"}
_WINDOWS = {"silver": 600_000, "gold": 300_000, "platinum": 180_000}  # a checked fact in most stretches this long
COVER_SHARE = 0.8  # ... "most" is 80% of them
LONGEST_GAP = {"gold": 900_000, "platinum": 480_000}  # and no stretch longer than this without one
QUIET_HALF = 0.5  # a stretch at least half silent (a timing check found no dialogue there) doesn't count
FACTS_EVERY_MS, FACTS_LEAST = 150_000, 5  # Platinum: one checked fact per 2.5 minutes of dialogue, at least 5
DOWN_VOTES_LEAST = 3  # a master note is voted down when at least this many counted votes are down, and more down than up
PEOPLE_LEAST, PEOPLE_LIKED = 10, 0.8  # Platinum: at least 10 people rated the title, 80% of them liked it
WEAK_HOSTS = ("kiddle.co", "fandom.com", "fandomwire.com", "tvtropes.org", "wikiwand.com", "everybodywiki.com",
              "dbpedia.org", "alchetron.com")  # copies of other sites: proof must link the source itself
_NUM_WORDS = {w: str(i) for i, w in enumerate(
    "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty".split(), start=2)}
_NUM_WORDS.update({"thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80",
                   "ninety": "90", "hundred": "100", "thousand": "1000"})
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_FACT_WORD = re.compile(r"[a-z0-9]+")
_COMMON = {"that", "this", "with", "from", "were", "was", "have", "been", "they", "their", "there", "which", "when",
           "what", "into", "about", "after", "before", "only", "also", "than", "then", "them", "film", "movie",
           "scene", "here", "made", "came", "many", "more", "most", "some", "used", "while"}


def numbers_in(text: str) -> set[str]:
    """Every number in a text as digits: "1,200" and "1200" are the same, "$16" is 16, and number words count
    ("twelve" is 12; "one" doesn't, since "one of the" is rarely a count)."""
    t = str(text)
    out = {m.replace(",", "") for m in _NUMBER.findall(t)}
    out |= {_NUM_WORDS[w] for w in re.findall(r"[a-z]+", t.lower().translate(_FOLD)) if w in _NUM_WORDS}
    return {n[:-2] if n.endswith(".0") else n for n in out}


def unproven_numbers(note: dict) -> list[str]:
    """Numbers and years a note states that none of its proof quotes contains (SPEC 3.8). "1990s" covers 1990."""
    quotes = " ".join(str(s.get("quote") or "") for s in _list(note.get("sources")) if isinstance(s, dict))
    have = numbers_in(quotes)
    return [n for n in sorted(numbers_in(note.get("text") or "") - have, key=lambda x: (len(x), x))
            if not any(h.startswith(n) and len(n) >= 3 for h in have)]


def _fact_words(text: str) -> set[str]:
    out = set()
    for w in _FACT_WORD.findall(str(text).lower().translate(_FOLD).replace("'", "")):
        if len(w) > 3 and w not in _COMMON:
            out.add(w[:-1] if w.endswith("s") and len(w) > 4 else w)  # "giants" and "giant" are the same word
    return out


def same_fact(a: str, b: str, near: bool = False) -> bool:
    """Do two notes say the same thing? At least half the shorter note's telling words (4 or more) are in the
    other; for notes within 5 minutes of each other (near), 3 shared words making up a third is enough."""
    return _same_words(_fact_words(a), _fact_words(b), near)


def _same_words(wa: set, wb: set, near: bool = False) -> bool:
    short = min(len(wa), len(wb))
    if short < 3:
        return False
    shared = len(wa & wb)
    return (short >= 4 and shared / short >= 0.5) or (near and shared >= 3 and shared / short >= 0.3)


def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(str(url)).hostname or ""
    except ValueError:  # not an address at all ("http://[")
        return ""


def proof_issues(note: dict) -> list[str]:
    """Why a note's proof isn't strong enough for a Gold master (SPEC 3.8): "weak-source", "not-permanent",
    "unproven-number". Empty when it is."""
    out = []
    for s in _list(note.get("sources")):
        if not isinstance(s, dict):
            continue
        host = _host(s.get("url") or "").lower()
        if any(host == w or host.endswith("." + w) for w in WEAK_HOSTS):
            out.append("weak-source")
        elif (host == "wikipedia.org" or host.endswith(".wikipedia.org")) and "oldid=" not in str(s.get("url")):
            out.append("not-permanent")
    if unproven_numbers(note):
        out.append("unproven-number")
    return sorted(set(out))


def _checked_in(note: dict, lang: str) -> bool:
    """Checked in a language: a person checked the fact against its proof, and the words shown in that language."""
    if note.get("reviewed") is not True:
        return False
    if _str(note.get("lang"), DEFAULT_LANG) == lang:
        return True
    tr = _translations(note).get(lang)
    return isinstance(tr, dict) and bool(tr.get("text")) and tr.get("reviewed") is True


def master_fingerprint(bundle: dict, lang: str) -> str:
    """What a reviewer signed off on (SPEC 3.8): the master's notes in this language, in time order. Any change
    to one of them (its time, length or words), or a note joining or leaving the master, gives another
    fingerprint; votes moving notes up or down the master don't."""
    import hashlib
    by_id = {n["id"]: n for n in _list(bundle.get("notes")) if usable(n)}
    rows = []
    for i in _master_ids(bundle):
        n = by_id[i]
        t = note_text(n, lang)
        if t and _checked_in(n, lang):  # the master of 3.8: official notes checked in this language
            rows.append([i, n["start_ms"], n["duration_ms"], t["text"]])
    rows.sort(key=lambda r: (r[1], r[0]))
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:16]


# Ranking the master (SPEC 3.9). A repository may compute its master from its notes, its maintainers' order and
# its viewers' votes, so the best-proven, best-liked facts lead however many a title has.
RANK_PRIOR, RANK_WEIGHT = 0.7, 4  # a note nobody has voted on counts as 70% liked, worth 4 votes
RANK_FRESH = 0.1  # extra for notes with few votes, so new facts get shown, and so get judged
OFF_LEAST, OFF_SHARE = 3, 0.35  # voted off: at least 3 people against (or a tenth of the voters), under 35% for


def _count(x) -> int:
    return x if isinstance(x, int) and not isinstance(x, bool) and x > 0 else 0


def note_votes(ratings: dict | None) -> dict[str, tuple[int, int]]:
    """{note id: (up, down)} from a ratings.json (Appendix C): its `counted` votes when it has them, else its raw
    counts. Anything malformed counts as no votes."""
    r = _dict(ratings)
    src = _dict(r.get("counted")) or _dict(r.get("notes"))
    return {i: (_count(_dict(v).get("up")), _count(_dict(v).get("down"))) for i, v in src.items() if isinstance(i, str)}


def liked(up: int, down: int) -> float:
    """How liked a note is, 0 to 1: its votes pulled toward RANK_PRIOR, plus RANK_FRESH shrinking as votes come."""
    n = up + down
    return (up + RANK_PRIOR * RANK_WEIGHT) / (n + RANK_WEIGHT) + RANK_FRESH / (n + 1) ** 0.5


def voted_off(up: int, down: int, voters: int = 0) -> bool:
    """Enough people against it: at least OFF_LEAST (or a tenth of the title's voters, if more), and under
    OFF_SHARE of the note's voters for it."""
    return down >= max(OFF_LEAST, -(-_count(voters) // 10)) and up < OFF_SHARE * (up + down)


def rank(bundle: dict, ratings: dict | None = None) -> dict:
    """The master a repository publishes (SPEC 3.9). Returns {"master": [ids], "out": {id: why}}: `out` names
    every usable note left out and why ("unchecked", "voted-off", "repeats:<id>").

    Contenders are usable notes with `reviewed` true that aren't voted off. They go
    strong proof first (proof_issues empty), then by liked(), then by place in the title's `official` (the
    maintainers' order), then by start_ms and id. Going down that order, a note that says the same fact as one
    already kept (same_fact) is left out."""
    b = _dict(bundle)
    r = _dict(ratings)
    votes = note_votes(r)
    voters = _count(r.get("voters"))
    hand: dict[str, int] = {}
    for k, i in enumerate(_list(b.get("official"))):
        if isinstance(i, str):
            hand.setdefault(i, k)
    seen, contenders, out = set(), [], {}
    for n in _list(b.get("notes")):
        if not usable(n) or n["id"] in seen:
            continue
        seen.add(n["id"])
        i = n["id"]
        up, down = votes.get(i, (0, 0))
        if n.get("reviewed") is not True:
            out[i] = "unchecked"
        elif voted_off(up, down, voters):
            out[i] = "voted-off"
        else:
            contenders.append((bool(proof_issues(n)), -liked(up, down), hand.get(i, len(hand)), n["start_ms"], i, n))
    contenders.sort(key=lambda c: c[:5])
    master, kept, index = [], [], {}
    for *_, i, n in contenders:
        words = _fact_words(n["text"])
        near = set()
        for w in words:
            near |= index.get(w, set())
        twin = next((kept[k][0] for k in sorted(near) if _same_words(words, kept[k][1])), None)
        if twin is not None:
            out[i] = "repeats:" + twin
            continue
        for w in words:
            index.setdefault(w, set()).add(len(kept))
        kept.append((i, words))
        master.append(i)
    return {"master": master, "out": out}


def _master_ids(bundle: dict) -> list[str]:
    ids = {n["id"] for n in _list(bundle.get("notes")) if usable(n)}
    out = []
    for i in _list(bundle.get("official")):
        if isinstance(i, str) and i in ids and i not in out:
            out.append(i)
    return out


def _quiet(stretches, span: int) -> list[tuple[int, int, int]]:
    """Silent stretches tidied for counting: clipped to the title, sorted, overlapping ones joined (so no moment is
    counted twice), each as (from, to, silent time before it)."""
    out: list[list[int]] = []
    for q0, q1 in sorted((max(0, q[0]), min(span, q[1])) for q in stretches):
        if q0 >= q1:
            continue
        if out and q0 <= out[-1][1]:
            out[-1][1] = max(out[-1][1], q1)
        else:
            out.append([q0, q1])
    done, before = [], 0
    for q0, q1 in out:
        done.append((q0, q1, before))
        before += q1 - q0
    return done


def _quiet_before(x: float, quiet) -> float:
    i = bisect.bisect_right(quiet, (x, float("inf"), 0)) - 1  # the last silent stretch starting at or before x
    if i < 0:
        return 0
    q0, q1, before = quiet[i]
    return before + min(x, q1) - q0


def _quiet_in(a: float, b: float, quiet) -> float:
    """How much of [a, b) is silent. `quiet` comes from _quiet, so a title with thousands of silent stretches and
    notes still grades quickly."""
    if not quiet:
        return 0
    if b - a > 3_600_000:  # a long run (the whole title, a gap between notes): by the running totals
        return _quiet_before(b, quiet) - _quiet_before(a, quiet)
    i = max(0, bisect.bisect_right(quiet, (a, float("inf"), 0)) - 1)  # a short one: add up the few it touches
    total = 0
    while i < len(quiet) and quiet[i][0] < b:
        total += max(0, min(b, quiet[i][1]) - max(a, quiet[i][0]))
        i += 1
    return total


def _round(x: float) -> int:
    """The nearest whole number, halves going up, so every Grader counts the same stretches (Python's own round
    sends 2.5 to 2 and JavaScript's to 3)."""
    return int(x + 0.5)


def _coverage(times: list[int], span: int, window: int, quiet) -> float:
    """Share of the title's equal stretches (about `window` long; mostly silent ones left out) holding a fact."""
    n = max(1, _round(span / window))

    def left_out(k: int) -> bool:  # a stretch at least half silent doesn't count
        a, b = span * k / n, span * (k + 1) / n
        return _quiet_in(a, b, quiet) >= (b - a) * QUIET_HALF
    # Only the stretches a silent stretch touches can be left out. Those wholly inside one are; the one at each
    # end is measured. Nothing here walks every stretch, so a file claiming a runtime of years costs nothing.
    inner: list[tuple[int, int]] = []  # runs of stretches wholly inside a silent stretch
    ends: set[int] = set()
    for q0, q1, _ in quiet:
        k0, k1 = q0 * n // span, min(n - 1, (q1 * n - 1) // span)
        ends.update((k0, k1))
        if k1 - k0 > 1:
            inner.append((k0 + 1, k1 - 1))
    gone = {k for k in ends if left_out(k)}
    starts = [a for a, _ in inner]

    def counts(k: int) -> bool:
        if k in gone:
            return False
        i = bisect.bisect_right(starts, k) - 1
        return not (i >= 0 and inner[i][0] <= k <= inner[i][1])
    total = n - sum(b - a + 1 for a, b in inner) - len(gone)
    hit = sum(1 for k in {t * n // span for t in times if 0 <= t < span} if counts(k))
    return hit / total if total else 1.0


def _gap(times: list[int], span: int, quiet) -> tuple[int, int, int]:
    """The longest stretch with no fact, silent parts not counted: (length, from, to)."""
    pts = [0] + sorted(t for t in times if 0 <= t <= span) + [span]
    best = (0, 0, 0)
    for a, b in zip(pts, pts[1:]):
        best = max(best, (int(b - a - _quiet_in(a, b, quiet)), a, b))
    return best


def _timing_ok(bundle: dict, notes: list[dict]) -> tuple[bool, list[str], list]:
    t = _dict(bundle.get("checks")).get("timing")
    if not isinstance(t, dict) or not isinstance(t.get("notes"), dict):
        return False, [n["id"] for n in notes], []
    off = [n["id"] for n in notes if not _int(t["notes"].get(n["id"]), 0) or t["notes"][n["id"]] != n["start_ms"]]
    quiet = [q for q in _list(t.get("quiet")) if isinstance(q, list) and len(q) == 2
             and all(_int(x, 0) for x in q) and q[0] < q[1]]
    return not off, off, quiet


def quality(bundle: dict, lang: str = DEFAULT_LANG, ratings: dict | None = None) -> dict:
    """A title's quality tier in one language (SPEC 3.8), and what it needs for the next one.

    Returns {"tier": "bronze" | "silver" | "gold" | "platinum" | None, "next": [...]}: `next` lists what stands
    between this tier and the one above, each {"need": code, ...details}, empty at Platinum. None means no tier:
    no note has text in the language. `ratings` is the title's ratings.json (Appendix C), if any."""
    # Only notes with proof count: a note without any is invalid (3.2) and earns nothing.
    bundle, ratings = _dict(bundle), _dict(ratings)
    notes = [n for n in _list(bundle.get("notes")) if usable(n) and note_text(n, lang)
             and any(isinstance(s, dict) and s.get("url") and s.get("quote") for s in _list(n.get("sources")))]
    if not notes:
        return {"tier": None, "next": [{"need": "notes"}]}
    ref = bundle.get("reference") if isinstance(bundle.get("reference"), dict) else {}
    runtime = ref["runtime_ms"] if _int(ref.get("runtime_ms"), 1) else None
    span = runtime or max(n["start_ms"] + n["duration_ms"] for n in notes)
    checked = [n for n in notes if _checked_in(n, lang)]
    timing_ok, unconfirmed, quiet = _timing_ok(bundle, checked)
    # Silent stretches count only while the check that found them still matches every note.
    quiet = _quiet(quiet, span) if timing_ok else []
    times = [n["start_ms"] for n in checked]

    # Silver: a person has checked facts across the whole title.
    cov = _coverage(times, span, _WINDOWS["silver"], quiet)
    if cov < COVER_SHARE:
        return {"tier": "bronze", "next": [{"need": "coverage", "window_ms": _WINDOWS["silver"], "have": round(cov, 2),
                                            "want": COVER_SHARE, "gap": list(_gap(times, span, quiet)[1:])}]}

    # Gold: a ranked master of checked notes with strong proof, spread through the title.
    nxt = []
    by_id = {n["id"]: n for n in notes}
    master = [by_id[i] for i in _master_ids(bundle) if i in by_id and _checked_in(by_id[i], lang)]
    mt = [n["start_ms"] for n in master]
    if not runtime:
        nxt.append({"need": "runtime"})
    if not master:
        nxt.append({"need": "master"})
    else:
        mcov = _coverage(mt, span, _WINDOWS["gold"], quiet)
        if mcov < COVER_SHARE:
            nxt.append({"need": "master-coverage", "window_ms": _WINDOWS["gold"], "have": round(mcov, 2),
                        "want": COVER_SHARE})
        g = _gap(mt, span, quiet)
        if g[0] > LONGEST_GAP["gold"]:
            nxt.append({"need": "gap", "from_ms": g[1], "to_ms": g[2], "longest_ms": LONGEST_GAP["gold"]})
        weak = {n["id"]: proof_issues(n) for n in master if proof_issues(n)}
        if weak:
            nxt.append({"need": "proof", "notes": weak})
        words = [_fact_words(note_text(n, lang)["text"]) for n in master]  # once per note, not once per pair
        reps = [[a["id"], b["id"]] for i, a in enumerate(master) for j, b in enumerate(master[i + 1:], i + 1)
                if _same_words(words[i], words[j])]
        if reps:
            nxt.append({"need": "repeats", "notes": reps})
    if nxt:
        return {"tier": "silver", "next": nxt}

    # Platinum: everything checked, dense even with spoilers hidden, timing confirmed, a reviewer watched it
    # through, and the people who rated it liked it.
    shown = [n for n in checked if n.get("spoiler") is not True]
    st = [n["start_ms"] for n in shown]
    left = [n["id"] for n in notes if not _checked_in(n, lang)]
    if left:
        nxt.append({"need": "check", "notes": left})
    pcov = _coverage(st, span, _WINDOWS["platinum"], quiet)
    if pcov < COVER_SHARE:
        nxt.append({"need": "coverage", "window_ms": _WINDOWS["platinum"], "have": round(pcov, 2),
                    "want": COVER_SHARE, "spoilers": False})
    g = _gap(st, span, quiet)
    if g[0] > LONGEST_GAP["platinum"]:
        nxt.append({"need": "gap", "from_ms": g[1], "to_ms": g[2], "longest_ms": LONGEST_GAP["platinum"],
                    "spoilers": False})
    talk = span - _quiet_in(0, span, quiet)
    want = max(FACTS_LEAST, _round(talk / FACTS_EVERY_MS))
    if len(checked) < want:
        nxt.append({"need": "facts", "have": len(checked), "want": want})
    timing = _dict(_dict(bundle.get("checks")).get("timing"))
    if not timing_ok:
        nxt.append({"need": "timing", "notes": unconfirmed})
    elif not _int(timing.get("runtime_ms"), 0) or abs(timing["runtime_ms"] - span) > span * 0.02:
        nxt.append({"need": "timing-runtime"})
    sign = _dict(_dict(bundle.get("checks")).get("signoff")).get(lang)
    if not isinstance(sign, dict) or sign.get("notes") != master_fingerprint(bundle, lang):
        nxt.append({"need": "signoff"})
    # The same votes that rank the master (3.9: `counted` when the file has it), and only on the master's notes: a
    # note the votes already took out of the master has had its say, and never needs deleting by hand.
    votes = note_votes(ratings)
    down = sorted(n["id"] for n in master if votes.get(n["id"], (0, 0))[1] >= DOWN_VOTES_LEAST
                  and votes[n["id"]][1] > votes[n["id"]][0])
    if down:
        nxt.append({"need": "voted-down", "notes": down})
    people = _dict(ratings.get("people"))
    up, dn = _count(people.get("up")), _count(people.get("down"))
    if up + dn < PEOPLE_LEAST:
        nxt.append({"need": "people", "have": up + dn, "want": PEOPLE_LEAST})
    elif up / (up + dn) < PEOPLE_LIKED:
        nxt.append({"need": "liked", "have": round(up / (up + dn), 2), "want": PEOPLE_LIKED})
    return {"tier": "gold" if nxt else "platinum", "next": nxt}


def _count(v) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def fetch_quality(imdb: str, season: int | None = None, episode: int | None = None, base: str = DIST) -> dict:
    """The title's {path}/quality.json (SPEC 3.8): {lang: {"tier", "next"}}. {} when it has none."""
    try:
        got = _get_json(f"{base}/{title_path(imdb, season, episode)}/quality.json")
    except (OSError, ValueError):
        got = None
    return got if isinstance(got, dict) else {}


# ---------------------------------------------------------------- following playback (SPEC 10.2)

PLAYBACK_STATES = ("playing", "paused", "buffering", "stopped")
JUMP_MS = 1_500    # a report further than this from the clock is a seek: jump to it
EASE_MS = 2_000    # a smaller difference is eased out over this long, so the clock never jumps or runs backwards
STALE_MS = 30_000  # playing with no report for this long: the screen is lost, and the clock stops


def _half_up(x: float) -> int:
    return int(x + 0.5) if x >= 0 else -int(-x + 0.5)


class Follower:
    """Follows playback on another screen from its reports (SPEC 10.2), for a second screen such as a phone.

    Call report() with each now-playing answer, at your own clock's time in ms (a monotonic clock), and at() as
    often as you draw: it gives the position now, the note on screen, the notes passed while following
    (`seen`) and those passed without being shown, by a seek or by starting partway (`skipped`), in time order.
    `notes` are the playing copy's notes, already fitted (SPEC 6); set_notes() swaps them when fresher ones
    arrive."""

    def __init__(self, notes: list[dict] | None = None):
        self.notes = sorted([n for n in _list(notes) if usable(n)], key=lambda n: (n["start_ms"], str(n.get("id"))))
        self.item = None
        self.state = "stopped"
        self.rate = 1.0
        self._pos = 0       # the report's position, at _at
        self._at = 0
        self._err = 0       # what is still being eased out, in ms, at _at
        self._last = None   # the position the feed has reached
        self.seen: list[str] = []
        self.skipped: list[str] = []

    def set_notes(self, notes: list[dict] | None) -> "Follower":
        """Fresher notes for the same copy: the feed is worked out again up to where it had reached."""
        last = self._last
        self.notes = Follower(notes).notes
        self.seen, self.skipped = [], []
        if last is not None:
            self._start_feed(last)
        return self

    def _clock(self, at_ms: int) -> int:
        if self.state != "playing":
            return self._pos
        dt = at_ms - self._at
        if dt > STALE_MS:
            dt = STALE_MS
        ease = self._err * max(0.0, 1 - dt / max(EASE_MS, -self._err / self.rate if self.rate > 0 else 0)) if dt >= 0 else self._err
        return max(0, _half_up(self._pos + dt * self.rate - ease))

    def _status(self, at_ms: int) -> str:
        if self.item is None:
            return "stopped"
        if self.state == "playing" and at_ms - self._at > STALE_MS:
            return "lost"
        return self.state

    def _start_feed(self, pos: int) -> None:
        for n in self.notes:
            if n["start_ms"] > pos:
                break
            (self.seen if pos < n["start_ms"] + n["duration_ms"] else self.skipped).append(n["id"])
        self._last = pos

    def _move(self, to: int, jumped: bool) -> None:
        frm = self._last
        if frm is None:
            self._start_feed(to)
            return
        if to < frm:  # back: notes after the new position haven't happened yet
            self.seen = [i for i in self.seen if self._start(i) <= to]
            self.skipped = [i for i in self.skipped if self._start(i) <= to]
        else:
            done = set(self.seen) | set(self.skipped)
            for n in self.notes:
                if frm < n["start_ms"] <= to and n["id"] not in done:
                    shown = not jumped or to < n["start_ms"] + n["duration_ms"]
                    (self.seen if shown else self.skipped).append(n["id"])
        self.seen.sort(key=self._order)
        self.skipped.sort(key=self._order)
        self._last = to

    def _start(self, nid: str) -> int:
        return next((n["start_ms"] for n in self.notes if n["id"] == nid), 0)

    def _order(self, nid: str):
        return next(((n["start_ms"], str(n["id"])) for n in self.notes if n["id"] == nid), (0, ""))

    def report(self, at_ms: int, item: str | None, state: str, position_ms: int, rate: float = 1.0) -> str:
        """One report: what is playing (`item`, any id; None when nothing is), its state, its position as of
        `at_ms`. Returns what the clock did: `start` (a new item), `stop`, `jump` (a seek, or a gap after the
        screen was lost), `state` (playing, paused or buffering changed), `ease` or `same`."""
        if state not in PLAYBACK_STATES:
            raise ValueError(f"state must be one of {', '.join(PLAYBACK_STATES)}")
        position_ms = max(0, int(position_ms))
        if item is None or state == "stopped":
            was = self.item
            self.item, self.state, self._pos, self._at, self._err = None, "stopped", position_ms, at_ms, 0
            self._last = None
            self.seen, self.skipped = [], []
            return "stop" if was is not None else "same"
        if item != self.item:
            self.item, self.state, self.rate = item, state, rate
            self._pos, self._at, self._err = position_ms, at_ms, 0
            self._last = None
            self.seen, self.skipped = [], []
            self._start_feed(position_ms)
            return "start"
        lost = self._status(at_ms) == "lost"
        before = self._clock(at_ms)
        self._move(before, False)
        diff = position_ms - before
        changed = state != self.state
        self.state, self.rate = state, rate
        self._pos, self._at = position_ms, at_ms
        if lost or abs(diff) > JUMP_MS:
            self._err = 0
            self._move(position_ms, True)
            return "jump"
        if changed or state != "playing":
            self._err = 0
            self._move(position_ms, False)
            return "state" if changed else ("same" if diff == 0 else "ease")
        self._err = diff
        return "ease" if diff else "same"

    def at(self, at_ms: int) -> dict:
        """Where things stand at `at_ms`: {"item", "state", "position_ms", "current", "seen", "skipped"}. `state`
        is also `lost` when a playing screen stopped reporting; `current` is the id of the note on screen or
        None."""
        status = self._status(at_ms)
        pos = self._clock(at_ms)
        if self.item is not None:
            self._move(pos, False)
        on = [n for n in self.notes if n["start_ms"] <= pos < n["start_ms"] + n["duration_ms"]] if self.item else []
        return {"item": self.item, "state": status, "position_ms": pos if self.item else 0,
                "current": on[-1]["id"] if on else None, "seen": list(self.seen), "skipped": list(self.skipped)}


def pick_session(sessions: list[dict] | None, player: str | None = None) -> dict:
    """Which now-playing session a second screen follows (SPEC 10.2). Only the viewer's own (`mine`) count. The
    one on `player` (a player id the viewer picked before); else the only one; else the only one playing. Returns {"session": the session or None, "ask": the sessions to ask the viewer to pick from,
    in the order given, empty unless the choice is theirs}."""
    mine = [s for s in _list(sessions) if isinstance(s, dict) and s.get("mine") is True]
    if player is not None:
        for s in mine:
            if isinstance(s.get("player"), dict) and s["player"].get("id") == player:
                return {"session": s, "ask": []}
    if len(mine) == 1:
        return {"session": mine[0], "ask": []}
    playing = [s for s in mine if s.get("state") == "playing"]
    if len(playing) == 1:
        return {"session": playing[0], "ask": []}
    return {"session": None, "ask": playing or mine}
