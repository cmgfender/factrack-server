"""The work the server does for one title, and a background queue to run it."""

from __future__ import annotations

import copy
import ctypes
import errno
import gc
import hashlib
import itertools
import json
import logging
import queue
import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
import traceback
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import httpx

from . import client as client_mod, llm as llm_mod
from .addresses import shown
from .config import UNFINISHED, Settings, Store, read_json, remove_if_old
from .generate import generate_notes
from .media import (NoSubtitles, OtherTimes, UnreadSubtitles, copy_tag, edition_name, embedded_text_streams, find_dialogue, making, match_to_video, named_otherwise, sidecar_candidates, stacked, unplaced_parts, video_duration_ms, known_duration_ms,
                    VIDEO_EXTS)
from .arrivals import MAX_NAMES, Soon
from .notify import Notifier
from .pictures import WHERE as PICTURES_WHERE, fit as fit_pictures, line_times, picture_streams
from .plex import PlexItem, PlexServer, _files, _rows, map_path, media_app, optimized_copy, own_subtitle_streams, plex_subtitle_streams
from .jellyfin import KINDS as SERVER_KINDS, MediaServer, canonical_id, item_key
from . import folders as folders_mod
from . import lookup as lookup_mod
from . import posters
from . import web_sources
from .sources import fetch_wikipedia, number_sources
from .srt import Cue, parse_srt, read_srt
from .sync import sync_track
from .render import legacy_to_combined_srt, legacy_to_srt, to_combined_srt, to_srt
from .writing import cannot_write, disk_trouble, mount_help, not_mounted, trouble_folder
from .track import build_track, edited_ids, playable, write_replacing
from .client import (COMMUNITY_REPO, SOURCES, TIERS, UNCHECKED_LABEL, cuts, languages, merge_bundles, pick_cut, quality,
                     to_cut, unchecked)
from .client import _number as fk_number, usable as fk_usable
from . import fill as fill_mod

log = logging.getLogger("factrack")

PICTURES_INSIDE = "pictures inside the video"  # what subtitle_source() says of a copy with only picture subtitles

def _give_back_memory() -> None:
    """After a job: what it used goes back to the system. Python's allocator keeps it otherwise, for good, and on a
    machine with 1 GB the media server beside this one wants it."""
    client_mod._words.cache_clear()  # the words of the last films' dialogue
    gc.collect()
    try:
        ctypes.CDLL(None).malloc_trim(0)
    except (OSError, AttributeError, TypeError):  # not Linux with glibc
        pass


REPOS_KNOWN = "collections-known.json"  # in the settings folder: the fact collections that have answered here
RESUMED = ("bulk", "bulk-community", "new", "nightly", "community")  # jobs that go on by themselves after a restart
# The tracks' names in Jellyfin and Emby. In this order by the alphabet: with its default settings, Jellyfin turns on
# the first subtitle file beside a film by itself, and nobody asked for the whole film's captions.
FACTS_NAME, BOTH_NAME = "Factrack", "Subtitles + Factrack"
OWN_SIGN = Settings.sub_prefix.strip()  # what stands before each fact unless the owner chose something else
SHORT_NAMES = 143  # bytes in a file name every drive takes; most take 255, encrypted folders (a Synology's) only this


def _name_fits(video: Path, code: str) -> bool:
    size = len(os.fsencode(f"{video.stem}.{code}.srt"))
    try:
        return size <= SHORT_NAMES or size <= os.pathconf(video.parent, "PC_NAME_MAX")
    except (OSError, ValueError, AttributeError):  # (not there just now, or Windows)
        return size <= 255


# An app asked for notes for a title someone is about to watch: the AI writes the stretch from where they start
# first (this long), saves those notes so the player can show them, then writes the rest of the title.
LIVE_FIRST_MS = 20 * 60_000
FILL_TRIGGERS = ("fill", "fill-manual", "app-fill")  # Maximalist: write notes for the empty stretches
ASKS_AI = ("bulk", "new", "nightly", "play", "manual", "regenerate", "fill", "fill-manual", "more-manual")  # (stop_ai)
MORE_TRIGGERS = ("more-manual", "app-more")  # Find more: new facts anywhere, for a title that already has notes
MORE_NOTES = 15  # the most notes one Find more adds


NOT_KEPT = object()  # Service.kept_bundle: nothing kept for that title that is still right


def _pack(bundle):
    """The repository and merged caches hold JSON. Keep large results compact between playback requests."""
    if bundle is None:
        return None
    return zlib.compress(json.dumps(bundle, separators=(",", ":")).encode(), 1)


def _unpack(data):
    return json.loads(zlib.decompress(data)) if isinstance(data, bytes) else data


def title_row(key: str, bundle: dict | None) -> dict | None:
    if not bundle or not bundle.get("notes"):
        return None
    return {"id": key, "title": bundle.get("title"), "ids": bundle.get("ids") or {}, "languages": languages(bundle),
            "notes": len(bundle["notes"]), "official": len(bundle.get("official", []))}


class _Kept:
    def __init__(self, key, source, bundle):
        # The highlights page reuses local bundles by identity. A list of hundreds of community
        # titles only needs their summaries. Reading a list should never unpack all their notes.
        self.data = copy.deepcopy(bundle) if source == "server" else _pack(bundle)
        self.row = copy.deepcopy(title_row(key, bundle))

    def read(self, *, private=False):
        if private and isinstance(self.data, dict):
            return copy.deepcopy(self.data)
        return _unpack(self.data)


# What follows the video's name (see _renamed_beside)
_RENAMED = re.compile(rf"(\.({re.escape(FACTS_NAME)}|{re.escape(BOTH_NAME)}))?(\.\d+)?\.srt")


class _Queue(queue.Queue):
    """The work queue, plus a way to put a title at the front (someone is waiting to watch it)."""

    def put_front(self, item) -> None:
        with self.not_full:
            try:
                self.queue.remove(item)  # already waiting further back: move it
            except ValueError:
                self.unfinished_tasks += 1
            self.queue.appendleft(item)
            self.not_empty.notify()

    def next(self, n: int) -> list:
        """The first n waiting, left where they are."""
        with self.mutex:
            return list(itertools.islice(self.queue, n))

    def position(self, item) -> int | None:
        """1 for the next title to run, None when it isn't waiting."""
        with self.mutex:
            try:
                return list(self.queue).index(item) + 1
            except ValueError:
                return None



class BeingWatched(Exception):
    """New subtitle files wait until nobody has the title open in Jellyfin (see _would_move_tracks)."""


DIDNT_LOOK = ". {app} hasn't looked for the new subtitles yet. Factrack asks again by itself."
WAITS_FOR_VIEWER = "Someone is watching this now. Its facts go on in your player once they've finished."
SESSIONS_S = 10  # how long one look at who is watching serves: a long job asks for every title


FROM_BEFORE = "from-an-earlier-install"  # the receipt of a file whose words this install can't all account for


class HandEdited(FileExistsError):
    """A facts file Factrack wrote has been changed by its owner since. It is never written over."""


def media_trouble(source: str, e: Exception, again: str = "Factrack tries again at its next look.") -> str:
    """What to do when the media server couldn't be read, in words (shown on the Library and in Settings). `again` is
    what follows an error of its own: a button someone just pressed doesn't press itself again."""
    name = media_app(source) if source != "files" else "the media folders"
    if isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (401, 403):
        return (f"{name} didn't accept Factrack's sign-in (it may have been signed out or its password changed). "
                f"Sign in to {name} again in Settings › Where your media is.")
    if isinstance(e, httpx.HTTPStatusError) and e.response.is_redirect:
        return (f"The address in Settings isn't {name} itself: it sends visitors on to another one. "
                f"Is there a sign-in page in front of {name}? {again}")
    if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 503:  # (while it starts, all three say this)
        return f"{name} is still starting, or busy. {again}"
    if isinstance(e, httpx.HTTPStatusError):
        return f"{name} answered with an error ({e.response.status_code}). {again}"
    if isinstance(e, (httpx.TransportError, httpx.DecodingError, httpx.TooManyRedirects)):
        return f"Couldn't reach {name}. Is it running, and is its address in Settings right? {again}"
    return f"Couldn't read {name}: {e or type(e).__name__}"


class LibrarySelectionError(ValueError):
    """The library list or connection changed while the owner was choosing libraries."""


class CommunityDown(Exception):
    """A note repository didn't answer (as opposed to answering that it has no notes for a title)."""


class CommunityOdd(CommunityDown):
    """A note repository answered, but not with facts or with "none": it is gone from an address that used to hold it,
    or something else answers there. What was read from it before stays; a title new here goes on without it."""

class Service:
    def __init__(self, store: Store, plex_transport: httpx.BaseTransport | None = None,
                 http_transport: httpx.BaseTransport | None = None, llm_factory=None,
                 media_transport: httpx.BaseTransport | None = None):
        self.store = store
        self._scan_lock = threading.Lock()
        self._media_lock = threading.Lock()
        self._rendering = 0
        self.connection_revision = secrets.token_hex(12)
        self._plex_looks: dict[tuple, object] = {}  # when Plex last looked through each library, at our last comparison
        self._sidecar_lock = threading.Lock()
        self._receipt_lock = threading.Lock()
        self._receipts_by_digest: dict[bytes, set[Path]] | None = None
        self._playing: dict[str, tuple[float, list]] = {}  # media server -> (when asked, sessions playing something)
        self._lengths: dict = {}  # (path, size, mtime) -> running time in ms, measured once per file
        self._why_none: dict[str, NoSubtitles] = {}  # title -> why item_dialogue found nothing, for _keep_as_written
        self.plex_transport = plex_transport
        self.media_transport = media_transport  # Jellyfin and Emby (tests swap in fakes)
        self.lookup_transport: httpx.BaseTransport | None = http_transport  # Wikidata and OpenSubtitles
        self.scan_errors: dict[str, str] = {}  # source -> why its last scan failed
        self._lookup_todo: list[dict] = []
        self._lookup_paths: tuple = ((), set())  # (see lookup_state)
        self._lookup_lock = threading.Lock()
        self._lookup_thread: threading.Thread | None = None
        self._lookup_cancel = threading.Event()
        self._lookup_wait = self._lookup_cancel.wait  # how a pause is taken when Wikidata doesn't answer
        self._told: dict[str, dict] = {}  # what Radarr and Sonarr said about files not read yet (folders.told)
        self.http_transport = http_transport
        self._repo_http: tuple | None = None  # (transport, client): the connection kept for reading repositories
        self._repo_http_lock = threading.Lock()
        self.web_transport: httpx.BaseTransport | None = None  # tests swap in a fake web
        self.web_address_ok = web_sources.public_address  # only pages on the public internet
        self.llm_factory = llm_factory or self._llm_from_settings
        self.items: dict[str, PlexItem] = {}
        # Reuse one lookup across the many titles in a list. Keep all copies in scan order.
        self._title_groups = None
        self._files_of: tuple | None = None  # (see titles_with)
        self._match_revision = 0
        self.index_loaded = False  # A successful scan can legitimately return no titles.
        self.libraries: list[dict] = []
        self.queue: _Queue = _Queue()
        self.arrivals = Soon()
        self.notifier = Notifier(store, lambda: self.queue.empty() and self.current is None, http_transport)
        self.current: str | None = None
        self._worker: threading.Thread | None = None
        self._community: dict[tuple[str, str], tuple[float, bytes | None, str]] = {}
        self._cache_lock = threading.Lock()
        self._reads: dict[object, tuple[str, str | None, int]] = {}
        self._index_epoch = 0
        self._forgotten = 0  # how often everything the community said was forgotten (see _read_whole)
        self._fits: OrderedDict[bytes, bytes] = OrderedDict()
        self._fit_lock = threading.Lock()
        self._bundles: dict[tuple, tuple] = {}  # (track key, source) -> (what it depends on, when, bundle)
        # Titles whose kept bundle was handed out past its time, to be built again by one background thread.
        self._refresh_wanted: set[tuple] = set()
        self._refresh_lock = threading.Lock()
        self._refresh_busy = False
        self.community_down = 0.0  # when a repository last failed to answer
        # Per repository: until when it isn't asked again after failing to answer. A repository that hangs instead
        # of refusing cost every title its full timeout, one after another: the title list apps ask for took minutes.
        self._repo_down_until: dict[str, float] = {}
        # Repositories whose index was read here before (kept over restarts, as fingerprints: an address can hold a
        # password), and those of them without one now -> titles in a row that weren't there either.
        known = store._read_json(store.root / REPOS_KNOWN, {})
        self._repos_known: dict[str, int] = {k: n for k, n in known.items() if type(n) is int  # -> titles it listed
                                             } if isinstance(known, dict) else {}
        self._repos_gone: dict[str, int] = {}
        self._odd: dict[tuple[str, str], float] = {}  # (repository, title) -> when its file couldn't be made sense of
        self._token_refused: tuple[str, float] | None = None  # the GitHub token GitHub said it doesn't know, and when
        self._token_said = ""  # the last one the log named
        self._index: dict[str, tuple[float, frozenset | None]] = {}  # per repository: the titles its index lists
        self._stale_indexes: set[str] = set()  # kept after a failed read, unsuitable for ruling out new notes
        self._index_prints: dict[str, dict[str, str]] = {}  # per repository: each title's index entry, to spot changes
        self._index_entries: dict[str, dict[str, dict]] = {}  # per repository: each title's index entry
        self._index_quality: dict[str, dict[str, dict]] = {}  # per repository: {path: {lang: tier}} it publishes
        self._small: dict[str, tuple[float, object]] = {}  # quality.json / ratings.json, cached
        # Per GitHub-published repository: (when last asked, ETag, commit) of its branch (see dist_commit).
        self._heads: dict[str, tuple[float, str | None, str | None]] = {}
        # The queue doesn't survive a restart: don't show it as running. A title that had notes (or the community's
        # notes) and was only being looked at again goes back to what it showed, with its notes, and is looked at
        # again (community notes only, never the AI) once the library has been read. Shown as "new" with its notes
        # still in Plex, it was left out of every community update until the next scheduled check.
        # A title still waiting in a long job (Get facts for every title, a first look at a library) keeps its place
        # and goes on by itself: a restart or an update in the middle left the rest undone until the next night. Not the
        # one being worked on: if that is what brought the server down, it would do so again at every start.
        self._resume: set[str] = set()
        self._switched = False  # the media comes from another place since the last scan
        self._resume_job: dict[str, tuple[int, str]] = {}  # title -> (its place in the queue, why it was queued)
        for stored, st in list(store.state.items()):
            key = stored.partition(":")[2] if stored.startswith("@") else stored
            if stored != store.state_key(key):
                continue
            if isinstance(st, dict) and st.get("status") in ("queued", "working"):
                if st.get("before") in ("ready", "empty", "missing"):
                    store.set_state(key, status=st["before"], progress=1, live=None,
                                    message="Interrupted by a restart: looked at again shortly.")
                    self._resume.add(key)
                elif st.get("before") in ("no-subs", "error"):
                    # Keep the failure visible and eligible for the scheduled retry, even without a catalog entry.
                    message = st.get("retry_message") or "Retry interrupted by a restart. Press Get facts to retry."
                    store.set_state(key, status=st["before"], live=None, progress=1, message=message)
                elif st["status"] == "queued" and st.get("queued_by") in RESUMED and type(st.get("place")) is int:
                    store.set_state(key, status="new", message="Goes on shortly: the server restarted.")
                    self._resume_job[key] = (st["place"], st["queued_by"])
                else:
                    store.set_state(key, status="new", message="Stopped by a restart. It runs again at the next "
                                    "scheduled check, or press Get facts.")
        self._stamps: dict[str, str | None] = {}  # title being worked on -> its files when that began (_stamp_read)
        self._nothing_yet = 0  # titles this job looked at that have no facts, for one line in the log
        self._ahead_none = 0  # for how many more titles there's nothing to read ahead
        self._ahead: dict[str, threading.Thread] = {}  # track key -> its community facts being read (_read_ahead)
        self._place = 0  # counts the titles put in the queue, to keep their order over a restart
        self._display_lock = threading.Lock()  # one whole-library rewrite for a display change at a time
        self._display_resuming = False
        self._display_thread: threading.Thread | None = None
        self._display_change: tuple[int, dict | None] = (0, None)  # (how many display changes, settings before the last)
        self._triggers: dict[str, str] = {}  # queued key -> what asked for it (manual, bulk, new, nightly, play, app)
        self._app_rests = 0.0  # until when a media app that answers slowly isn't asked for each title
        self._ai_stops = 0  # how many times Stop the AI was pressed
        self._from_ms: dict[str, int] = {}  # queued by an app: where the viewer starts watching

    # ---- Plex ----
    def plex(self) -> PlexServer:
        s = self.store.settings
        return PlexServer(s.plex_url, s.plex_token, s.client_id, transport=self.plex_transport,
                          verify=s.plex_verify_tls)

    def media_server(self, kind: str) -> MediaServer:
        """The Jellyfin or Emby server in Settings."""
        s = self.store.settings
        return MediaServer(kind, getattr(s, f"{kind}_url"), getattr(s, f"{kind}_token"), getattr(s, f"{kind}_user_id"),
                           device_id=s.client_id or "factrack", transport=self.media_transport)

    def library_print(self) -> tuple | None:
        """A cheap sign of whether the media server's chosen libraries changed: one small request, never a read of
        every title. Plex gives each library's last content change; Jellyfin and Emby give their title counts. None
        for media folders (looking at them would wake sleeping disks; the scheduled check covers them) or when
        there's no media server."""
        s = self.store.settings
        source = (s.sources() or [None])[0]
        if source == "plex":
            srv = self.plex()
            try:
                wanted = set(s.libraries)
                rows = _rows(srv._get("/library/sections"), "Directory")
                return ("plex",) + tuple(sorted(
                    (str(d.get("key")), str(d.get("contentChangedAt") or d.get("updatedAt") or d.get("scannedAt") or ""))
                    for d in rows if str(d.get("key")) in wanted))
            finally:
                srv.client.close()
        if source in ("jellyfin", "emby"):
            srv = self.media_server(source)
            try:
                counts = srv._get("/Items/Counts", UserId=srv.user_id) if srv.user_id else srv._get("/Items/Counts")
                if not isinstance(counts, dict):
                    return None
                return (source,) + tuple(sorted((str(k), str(v)) for k, v in counts.items() if isinstance(v, int)))
            finally:
                srv.client.close()
        return None

    def unread_titles(self, since: float) -> set[str]:
        """Titles Jellyfin or Emby saved since then that aren't among those read from it. A film swapped for a better
        copy, or renamed, comes back as another title there, while the counts in `library_print` stay the same."""
        source = (self.store.settings.sources() or [None])[0]
        if source not in ("jellyfin", "emby"):
            return set()
        srv = self.media_server(source)
        try:
            return {item_key(source, i) for i in srv.saved_since(since)} - self.items.keys()
        finally:
            srv.client.close()

    def versions_changed(self, since: float) -> bool:
        """Whether a title already read has got, lost or renamed one of its versions since then. Another version of a
        film is no new title in Jellyfin: the counts stay as they were and only the film itself is saved again, so a
        4K copy put beside a 1080p one had no facts until the next scheduled check."""
        source = (self.store.settings.sources() or [None])[0]
        if source == "plex":
            return self._plex_files_changed()
        if source not in SERVER_KINDS:
            return False
        srv = self.media_server(source)
        try:
            saved = srv.saved_versions(since)
        finally:
            srv.client.close()
        if saved is None:
            return True
        for item_id, files in saved.items():
            if not files or (item := self.items.get(item_key(source, item_id))) is None:
                continue
            later = {f for stack in item.extra.get("parts") or [] for f in stack[1:]}
            if set(files) != set(item.files) - later:
                return True
        return False

    def _plex_files_changed(self) -> bool:
        """Plex says nothing about a file that got another name (its title keeps its key and its dates, and the library
        its "content changed"): only that it looked through the library again. The files are compared after each such
        look. Titles that differ keep the answer True until they have been read."""
        px = self.plex()
        try:
            wanted = set(self.store.settings.libraries)
            looked = {str(d.get("key")): (d.get("scannedAt"), d.get("type") == "show")
                      for d in _rows(px._get("/library/sections"), "Directory") if str(d.get("key")) in wanted}
            revision = self.connection_revision
            for key, (at, show) in looked.items():
                seen = self._plex_looks.get((revision, key))
                if at is None or seen == at:
                    continue
                if seen is not None:
                    for title, files in px.files_now(key, show).items():
                        item = self.items.get(title)
                        if item is not None and files and set(files) != set(item.files):
                            return True
                self._plex_looks[(revision, key)] = at
            return False
        finally:
            px.client.close()

    def _scan_server(self, source: str, selected: list[str] | None = None) -> tuple[list[dict], dict[str, PlexItem]]:
        s = self.store.settings
        srv = self.plex() if source == "plex" else self.media_server(source)
        field = "libraries" if source == "plex" else f"{source}_libraries"
        # Compare Jellyfin GUIDs by identity, but send the server's spelling
        # back as ParentId. Plex and Emby keys are opaque.
        wanted = {canonical_id(source, key) for key in (getattr(s, field) if selected is None else selected)}
        try:
            libs = srv.libraries()
            if selected is not None and wanted.difference(canonical_id(source, lib["key"]) for lib in libs):
                raise LibrarySelectionError("A selected library is no longer available. Reload the list and choose again.")
            items: dict[str, PlexItem] = {}
            for lib in libs:
                lib["source"] = source
                if canonical_id(source, lib["key"]) in wanted:
                    try:
                        rows = srv.items(lib)
                    except httpx.HTTPError as e:
                        e.library = lib["title"]  # (setup says which one, so it can be left out)
                        raise
                    for it in rows:
                        it.extra["library"] = lib["title"]
                        items[it.rating_key] = it
            return libs, items
        finally:
            srv.client.close()

    def note_arrival(self, revision: str, files: dict) -> bool:
        """Record file hints for a single connection. Return whether to schedule a folder scan."""
        with self._media_lock:
            s = self.store.settings
            if revision != self.connection_revision or not s.auto_new_media or not s.sources():
                return False
            if "files" not in s.sources():
                self.arrivals.tell(files)
                return False
            for name, hit in files.items():
                # Keep separate hints for two shows with the same season and episode filenames.
                path = hit.get("path") or name
                if hit["ids"] and (path in self._told or len(self._told) < MAX_NAMES):
                    self._told[path] = hit
            return True

    def change_media(self, kind: str, *, disconnect: bool = False, server_id: str = "", **updates) -> list[str]:
        """Replace a connection and its index together. Serialize with scans so an old
        response cannot refill the index after switching to another media server."""
        with self._scan_lock, self._media_lock:
            s = self.store.settings
            active = s.sources()
            profiles = dict(s.media_profiles)
            # Bind legacy status records to the old address before forgetting it.
            for source in active:
                if source != "files" and source not in profiles:
                    profiles[source] = s.media_profile(source, getattr(s, f"{source}_url"),
                                                       user=getattr(s, f"{source}_user_id", ""))
            same = kind in active and not disconnect
            if not disconnect and kind != "files":
                previous = profiles.get(kind)
                new = s.media_profile(kind, updates[f"{kind}_url"], server_id,
                                      updates.get(f"{kind}_user_id", ""), previous)
                same = same and previous is not None and previous["scope"] == new["scope"]
                profiles[kind] = new
            elif same:
                same = s.media_folders == updates["media_folders"]

            reset = kind in active if disconnect else not same
            if reset and (self._triggers or self.current or self._rendering):
                raise LibrarySelectionError("Factrack is still updating titles. Wait for it to finish and try again." + (
                    " Stop the AI, in the Library, makes that sooner." if self.ai_waiting() else ""))
            clear = {kind} if disconnect else {"plex", "files", *SERVER_KINDS} - {kind}
            if "plex" in clear:
                updates.update(plex_url="", plex_token="", plex_name="", libraries=[])
            if "files" in clear:
                updates["media_folders"] = []
            for other in SERVER_KINDS:
                if other in clear:
                    updates.update({f"{other}_url": "", f"{other}_token": "", f"{other}_user_id": "",
                                    f"{other}_name": "", f"{other}_libraries": []})
            if reset:
                updates["path_mappings"] = {}
                if kind != "files":
                    updates["libraries" if kind == "plex" else f"{kind}_libraries"] = []
            self.store.update_settings(media_profiles=profiles, **updates)
            if reset:
                self.connection_revision = secrets.token_hex(12)
                self.index_loaded = False
                self.items, self.libraries, self.scan_errors = {}, [], {}
                self._title_groups = None
                self._resume.clear()
                self._resume_job.clear()
                self._switched = True
                self._playing.clear()
                self._cancel_lookups()
                self.notifier.reset()
                self.arrivals.clear()
                self._told.clear()
            return [source for source in active if source != kind] if not disconnect else []

    @contextmanager
    def restoring(self):
        """Keep scans and late folder results out of the restore. Invalidate them only on success."""
        with self._scan_lock, self._media_lock:
            if not self.queue.empty() or self.current is not None or self._triggers or self._rendering:
                raise LibrarySelectionError("Factrack is working on titles just now. Restore when it's done.")
            yield
            self._playing.clear()
            self._cancel_lookups()
            self.connection_revision = secrets.token_hex(12)
            self.index_loaded = False
            self.items, self.libraries, self.scan_errors = {}, [], {}
            self._title_groups = None
            self._resume.clear()
            self._resume_job.clear()
            self._told.clear()
            self.arrivals.clear()
        self.notifier.reset()
        with self._receipt_lock:
            self._receipts_by_digest = None
        self.forget_community(None)

    def select_libraries(self, source: str, keys: list[str], mappings: dict[str, str],
                         revision: str | None = None) -> int:
        """Read the proposed selection once. An ordinary rescan may fall back to cached titles,
        but saving a different selection must succeed for every library before changing settings."""
        s = self.store.settings

        def connection():
            return (s.sources(), getattr(s, f"{source}_url"), getattr(s, f"{source}_token"),
                    getattr(s, f"{source}_user_id", ""))

        before = connection()
        with self._scan_lock:
            if revision is not None and revision != self.connection_revision:
                raise LibrarySelectionError("The media connection changed. Reload the library list and choose again.")
            if before[0] != [source] or before != connection():
                raise LibrarySelectionError("The media connection changed. Reload the page and choose again.")
            libraries, items = self._scan_server(source, selected=keys)
            if before != connection():
                raise LibrarySelectionError("The media connection changed. Reload the page and choose again.")
            field = "libraries" if source == "plex" else f"{source}_libraries"
            self.store.update_settings(**{field: keys}, path_mappings={**s.path_mappings, **mappings})
            return self._apply_scan([source], libraries, items, {})

    def scan(self) -> int:
        """Reload every title from where the media is: the chosen Plex, Jellyfin and Emby libraries, and the media
        folders. A source that doesn't answer keeps the titles it had; only when every one fails is that an error.
        One scan at a time: the 10-minute watch, a webhook, the button and a settings change can all start one, and
        a slow one finishing last would put back what an earlier settings change took away."""
        with self._scan_lock:
            return self._scan()

    def _scan(self) -> int:
        sources = self.store.settings.sources()
        items: dict[str, PlexItem] = {}
        libraries: list[dict] = []
        errors: dict[str, str] = {}
        first_error: Exception | None = None
        for source in sources:
            try:
                if source == "files":
                    extras: list[Path] = []
                    moved: dict[str, str] = {}
                    strays: list[Path] = []
                    st_ = self.store.settings
                    with self._media_lock:
                        told, learned = dict(self._told), {}
                    found, todo = folders_mod.scan(st_.media_folders, st_.file_matches, self.store.lookups(), extras,
                                                   moved, strays, tuple(self._all_codes()), told, learned)
                    if learned:
                        self.store.save_lookups(learned)
                        with self._lookup_lock:
                            self._lookup_todo = [t for t in self._lookup_todo if t["path"] not in learned]
                    # A correction might have arrived during the scan. A failed save
                    # must also leave its hints available for the next attempt.
                    with self._media_lock:
                        for name, hit in told.items():
                            if self._told.get(name) is hit:
                                del self._told[name]
                    self._clear_extras(extras)
                    self._clear_strays(strays)
                    if moved:  # the owner's picks go with their files, so going back to a guess still works
                        picks = {moved.get(k, k): v for k, v in self.store.settings.file_matches.items()}
                        self.store.update_settings(file_matches=picks)
                        log.info("Kept your Fix match for %d moved file%s", len(moved), "" if len(moved) == 1 else "s")
                    got = {it.rating_key: it for it in found}
                    for it in got.values():
                        it.extra["library"] = Path(it.extra.get("root") or "Folders").name
                    self._queue_lookups(todo)
                    libs = [{"key": f, "title": f, "type": "mixed", "source": "files", "locations": [f]}
                            for f in self.store.settings.media_folders]
                else:
                    libs, got = self._scan_server(source)
            except (httpx.HTTPError, OSError, ValueError) as e:
                errors[source] = media_trouble(source, e)
                first_error = first_error or e
                log.warning("Couldn't read the titles from %s: %s", media_app(source) if source != "files" else "the media folders", e)
                got = {k: it for k, it in list(self.items.items()) if it.source == source}
                libs = [lib for lib in self.libraries if lib.get("source") == source]
            libraries += libs
            items.update(got)
        if sources and len(errors) == len(sources) and not items and first_error is not None:
            self.scan_errors = errors
            raise first_error
        return self._apply_scan(sources, libraries, items, errors)

    def _apply_scan(self, sources: list[str], libraries: list[dict], items: dict[str, PlexItem],
                    errors: dict[str, str]) -> int:
        self.items, self.libraries, self.scan_errors = items, libraries, errors
        self._title_groups = None
        self.index_loaded = True
        resume, self._resume = [k for k in self._resume if k in items], set()
        for key in resume:  # interrupted by a restart (see __init__): the community's notes again, never the AI
            if (self.store.get_state(key).get("status") or "new") in ("ready", "empty", "missing"):
                self.enqueue(key, "community")
        job, self._resume_job = self._resume_job, {}
        waiting = sorted((k for k in job if k in items and self.store.get_state(k).get("status") == "new"), key=job.get)
        for key in waiting:
            self.enqueue(key, job[key][1])
        if waiting:
            log.info("Going on with %d titles that were waiting when the server stopped", len(waiting))
        self._adopt_states(items)
        switched, self._switched = self._switched and bool(items), self._switched and not items
        for key, it in items.items():
            if self._known_at_last(key, it):
                continue
            st = self.store.get_state(key)
            was = st.get("track_key")
            if was and it.track_key and was != it.track_key and st.get("status") not in ("queued", "working"):
                if isinstance(st.get("files"), list) and sorted(st["files"]) != sorted(it.files):
                    self._clear_beside_gone(key, it, st["files"])  # matched again and its file replaced, in one go
                    self.store.set_state(key, files=list(it.files))
                self._match_changed(key, it)
                continue
            # (a title that has since lost its dialogue subtitles still has the files written before beside it)
            if ((st.get("status") in ("ready", "empty") or st.get("sidecar") and st.get("status") in ("no-subs", "error"))
                    and isinstance(st.get("files"), list) and it.files and sorted(st["files"]) != sorted(it.files)):
                self._files_changed(key, it, st["files"])
                continue
            if switched and (self.written_elsewhere(key, it)
                             or st.get("status") in ("ready", "empty") and st.get("look") != self._look()):
                self.enqueue(key, "community")
                continue
            if not st and it.track_key and self.store.load_track(it.track_key):
                # Facts saved here for a title this server hasn't seen under this id: its video was renamed in a
                # media folder, or it was removed from the media app and added again. It said Ready with no files
                # beside the video, for good when the community was off. Write them (never the AI).
                self.store.set_state(key, status="ready", message="Track on disk")
                self.enqueue(key, "community")
        if not errors:
            self._clear_left_behind(items)
        log.info("Scanned %s: %d titles", ", ".join(media_app(x) if x != "files" else "media folders" for x in sources)
                 or "nothing (no media set up yet)", len(items))
        if items:
            self._upgrade_subtitles()
            self._resume_display_change()
        return len(items)

    def _known_at_last(self, key: str, item: PlexItem) -> bool:
        """A title skipped because nobody knew yet which film or episode it is, and now it's known: the media server
        finished matching it, it was matched by hand there, or its name was looked up. It gets its facts now. Every
        automatic check passed skipped titles by, so one added a moment before it was matched never got any."""
        st = self.store.get_state(key)
        if st.get("status") != "skipped" or not item.track_key:
            return False
        s = self.store.settings
        asked = st.get("queued_by")
        self.store.set_state(key, status="new", message="", skipped_at=None)
        if asked in ("bulk", "bulk-community"):
            self.enqueue(key, asked)
        elif s.auto_new_media or s.nightly_scan:
            self.enqueue(key, "new" if s.auto_new_media else "nightly")
        return True

    # Changed whenever an update writes subtitle files differently: titles already sent are written again once.
    # 12-29.13: a subtitle file of another cut is followed scene by scene, and another film's isn't used
    SUBTITLE_FORMAT = "2026-12-29.13"  # .11: Jellyfin shows the track as "Factrack"; .12: a fact whose line is broken up another way moves to its place

    UPGRADE_RETRY_S = 600  # titles the rewrite couldn't reach are tried again at a later scan, this far apart

    def _upgrade_subtitles(self) -> None:
        """After an update that changed how subtitle files are written, write every title's files again once, in
        the background (no AI, no network): until then they'd keep the old version's problems. Nothing here runs on
        the scan itself, which answers the page.

        A title whose files couldn't be looked at just then (the community repository didn't answer, the media
        share wasn't mounted yet) is remembered in subtitle-format.pending and tried again after later scans, also
        after a restart: marked done with the rest, it kept the old version's files until its facts next changed."""
        thread = getattr(self, "_upgrade_thread", None)
        if getattr(self, "_subtitles_checked", False):
            if (not getattr(self, "_upgrade_pending", None) or (thread is not None and thread.is_alive())
                    or time.monotonic() - getattr(self, "_upgrade_tried", 0.0) < self.UPGRADE_RETRY_S):
                return
        self._subtitles_checked = True
        self._upgrade_tried = time.monotonic()
        marker = self.store.root / "subtitle-format"
        waiting = self.store.root / "subtitle-format.pending"

        def run():
            try:
                current = marker.read_text(encoding="utf-8", errors="replace").strip() == self.SUBTITLE_FORMAT
            except OSError:
                current = False
            deferred: set[str] = set()
            if current:
                try:
                    listed = json.loads(waiting.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    listed = []
                pending = [k for k in listed if isinstance(k, str)] if isinstance(listed, list) else []
                if not pending:
                    self._upgrade_pending = set()
                    return
                previous = vars(self.store.settings).copy()
                done = 0
                for key in pending:
                    item = self.items.get(key)
                    if item is None:
                        continue  # no longer in the library
                    try:
                        done += self._rerender(key, item, previous, deferred)
                    except Exception:  # noqa: BLE001 - one title's trouble mustn't stop the rest
                        log.error("Updating subtitle files for %s failed: %s", key, traceback.format_exc())
                if done:
                    log.info("Subtitle files written again for this version: %d more title%s", done,
                             "" if done == 1 else "s")
            elif (self.store.root / "sidecars").is_dir():  # files written by an earlier version: bring them up to date
                try:
                    n = self.rerender_all(deferred=deferred)
                except Exception:  # noqa: BLE001 - try again after the next start
                    log.error("Updating subtitle files failed: %s", traceback.format_exc())
                    self._upgrade_pending = set()
                    return
                log.info("Subtitle files written again for this version: %d titles", n)
            if not current:
                self._look_again_for_subtitles()
            if deferred:
                log.info("%d title%s couldn't be looked at just now (the community or the media folder wasn't "
                         "reachable): their subtitle files are written again at a later check", len(deferred),
                         "" if len(deferred) == 1 else "s")
            self._upgrade_pending = deferred
            try:
                if deferred:
                    write_replacing(waiting, json.dumps(sorted(deferred)) + "\n")
                else:
                    waiting.unlink(missing_ok=True)
                if not current:
                    write_replacing(marker, self.SUBTITLE_FORMAT + "\n")
            except OSError as e:
                log.warning("Couldn't note the subtitle format: %s", e)
        self._upgrade_thread = threading.Thread(target=run, daemon=True, name="subtitle-upgrade")
        self._upgrade_thread.start()

    def _look_again_for_subtitles(self) -> None:
        """After an update, titles the version before found no subtitles for are looked at again, when there are
        facts for them (no AI): this one may read more kinds. The nightly check would, but until then their pages
        say the new version can't do what it was installed for."""
        from .logs import version
        s = self.store.settings
        if not (s.nightly_scan or s.community_updates):
            return
        queued = 0
        for key, item in list(self.items.items()):
            state = self.store.get_state(key)
            if state.get("status") != "no-subs" or not item.track_key:
                continue
            if (state.get("nosubs_stamp") or "").split(" ")[0] == version() or not self.may_have_community_notes(item.track_key):
                continue
            queued += bool(self.enqueue_if_current(item, "community"))
        if queued:
            log.info("Looking again for subtitles, now that this version can read more of them: %d title%s", queued,
                     "" if queued == 1 else "s")

    # ---- files the name couldn't settle: look them up in the background ----
    LOOKUP_RETRY_S = 7 * 86400  # a title not found is tried again a week later (catalogues grow)
    LOOKUP_PAUSES_S = (60, 120, 300, 900, 1800)  # when Wikidata is too busy or can't be reached, then the next scan

    def _cancel_lookups(self) -> None:
        """A disconnected folder's pending requests and late replies no longer belong to this library."""
        with self._lookup_lock:
            self._lookup_todo.clear()
            self._lookup_cancel.set()
            self._lookup_cancel = threading.Event()
            self._lookup_wait = self._lookup_cancel.wait
            self._lookup_thread = None

    def _queue_lookups(self, todo: list[dict]) -> None:
        done = self.store.lookups()
        now = time.time()
        fresh = [t for t in todo if t["path"] not in done or (not done[t["path"]].get("ids")
                                                                and now - done[t["path"]].get("at", 0) > self.LOOKUP_RETRY_S)
                 or lookup_mod.outdated(done[t["path"]])]
        if not fresh:
            return
        with self._lookup_lock:
            queued = {t["path"] for t in self._lookup_todo}
            self._lookup_todo += [t for t in fresh if t["path"] not in queued]
            if self._lookup_thread is None or not self._lookup_thread.is_alive():
                self._lookup_thread = threading.Thread(target=self._run_lookups, args=(self._lookup_cancel,), daemon=True)
                self._lookup_thread.start()

    def _run_lookups(self, cancel: threading.Event | None = None) -> None:
        try:
            self._look_up_all(cancel)
        finally:
            self._save_matches()

    def _save_matches(self) -> None:
        try:
            self.store.flush_lookups()
        except OSError as e:
            log.warning("Couldn't save which titles the files are: %s", e)

    def _look_up_all(self, cancel: threading.Event | None) -> None:
        cancel = cancel or self._lookup_cancel
        searched: dict = {}  # every episode of a show has the same name to look up: once per run is enough
        failed = 0  # times in a row that nobody answered
        while True:
            with self._lookup_lock:
                if cancel.is_set() or not self._lookup_todo:
                    return
                t = self._lookup_todo.pop(0)
                wait = self._lookup_wait
            before = self.store.lookup(t["path"])
            try:
                found = self.look_up(t, searched)
            except Exception as e:
                code = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
                if not (isinstance(e, httpx.TransportError) or code == 429 or code and code >= 500):
                    log.info("Couldn't look up %s: %s", t["path"], e)
                    continue  # this one only: again at the next scan
                # Offline, or too many questions: wait, then go on with the same title. Asking about every other
                # title right away got the same answer for all of them, and left them without facts until the next day.
                with self._lookup_lock:
                    if cancel.is_set():
                        return
                    if failed >= len(self.LOOKUP_PAUSES_S):
                        self._lookup_todo.clear()
                    else:
                        self._lookup_todo.insert(0, t)
                    left = len(self._lookup_todo)
                if not left:
                    for k in [k for k, st in list(self.store.state.items()) if isinstance(st, dict)
                              and st.get("message") == LOOKING_UP]:
                        self.store.set_state(k, message=LOOK_UP_LATER)
                    log.warning("Titles couldn't be looked up by name: Wikidata didn't answer (%s). The next check of "
                                "your folders tries again.", code or type(e).__name__)
                    return
                pause = self.LOOKUP_PAUSES_S[failed]
                asked = e.response.headers.get("retry-after", "") if code else ""
                pause = min(max(pause, int(asked)), self.LOOKUP_PAUSES_S[-1]) if asked.isdecimal() else pause
                failed += 1
                minutes = -(-pause // 60)
                log.info("Wikidata didn't answer (%s). %d title%s waiting to be looked up; trying again in %d minute%s",
                         code or type(e).__name__, left, "" if left == 1 else "s", minutes, "" if minutes == 1 else "s")
                self._save_matches()
                wait(pause)
                continue
            failed = 0
            # Serialize only the commit with scans. The remote request must
            # never delay disconnecting or allow a late reply to repopulate it.
            with self._scan_lock:
                if cancel.is_set():
                    return
                if (self.store.lookup(t["path"]) or {}).get("by") == "arr":
                    continue  # Radarr or Sonarr said which title it is meanwhile
                cached = found.pop("cached", False)
                try:
                    self._apply_lookup(t["path"], found, before)
                except OSError as e:
                    log.warning("Couldn't apply the match for %s: %s. The next folder scan will try again.", t["path"], e)
            if not cached:
                time.sleep(0.5)  # be gentle with Wikidata

    def _apply_lookup(self, path: str, found: dict, before: dict | None) -> None:
        self.store.save_lookup(path, found)
        if found.get("ids"):
            self._refresh_file(path)
        elif lookup_mod.outdated(before):  # a title it got wrong loses that title's notes
            self._unmatched(path, before)
        key = folders_mod.item_key(folders_mod.file_id(path))
        for k in (key, *self._more_episodes(key)):
            it = self.items.get(k)
            if it and not self._known_at_last(k, it) and self.store.get_state(k).get("message") == LOOKING_UP:
                self.store.set_state(k, message=it.unmatched_reason())

    def _unmatched(self, path: str, before: dict) -> None:
        """An earlier lookup matched this file by name to a title it can't surely be (more than one has the name): the
        subtitle files beside it hold that title's notes. They go, and the owner picks the title on its page."""
        owners = [k for k, _ in self.titles_with([path])]  # with S01E01-E02, each episode's title
        if any(self.store.get_state(k).get("status") in ("queued", "working") for k in owners):
            return  # being written right now: the next scan's lookup decides
        for k in owners:
            self.drop_sidecars(self.items[k])
        if folders_mod.item_key(folders_mod.file_id(path)) in self.items:
            self._refresh_file(path)
        log.info("%s: more than one title is called %s, so it was unmatched; pick the right one on its page",
                 path, before.get("title") or "this")
        for k in owners:
            self.store.set_state(k, status="new", message="More than one title has this name. Pick the right one "
                                 "with Fix match.", track_key=None, notes=0, origin=None, sidecar=None,
                                 community_ids=[], community_print="")

    def look_up(self, t: dict, searched: dict | None = None) -> dict:
        """The file's hash at OpenSubtitles (with an API key), then its name and year at Wikidata."""
        s = self.store.settings
        with httpx.Client(transport=self.lookup_transport, timeout=20) as c:
            if s.opensubtitles_api_key:
                try:
                    h, size = folders_mod.fk.file_hash(t["path"])
                    hit = lookup_mod.by_hash(h, size, s.opensubtitles_api_key, client=c)
                    if hit and hit["kind"] == t["kind"]:
                        return {"ids": hit["ids"], "title": hit.get("title"), "year": hit.get("year"), "by": "hash",
                                "at": time.time(), "v": lookup_mod.VERSION}
                except (OSError, httpx.HTTPError, ValueError) as e:
                    log.info("OpenSubtitles didn't answer for %s: %s", t["path"], e)
            sig = (lookup_mod.norm(t["title"]), t.get("year"), t["kind"])
            cached = searched is not None and sig in searched
            if not cached:
                hit = lookup_mod.best(lookup_mod.search(t["title"], t.get("year"), t["kind"], client=c), t["title"],
                                      t.get("year"), t["kind"])
                if searched is not None:
                    searched[sig] = hit
            hit = searched[sig] if cached else hit
        extra = {"cached": True} if cached else {}
        if hit:
            log.log(logging.DEBUG if cached else logging.INFO,  # (a show's first episode says it for all of them)
                    "Matched %s to %s (%s) by its name", t["path"], hit["title"], hit.get("year"))
            return {"ids": hit["ids"], "title": hit["title"], "year": hit.get("year"), "by": "name", "at": time.time(),
                    "v": lookup_mod.VERSION, **extra}
        return {"ids": {}, "at": time.time(), "v": lookup_mod.VERSION, **extra}

    def _more_episodes(self, key: str) -> list[str]:
        """The titles of the other episodes a file holds (S01E01-E02). Not found by looking through the library: one
        pass for each of thousands of files took longer than everything else about them."""
        first = getattr(self.items.get(key), "episode", None)
        return [k for n in range(first + 1, first + folders_mod.MAX_EPISODES_PER_FILE + 1)
                if (k := f"{key}-e{n}") in self.items] if isinstance(first, int) else []

    def _refresh_file(self, path: str) -> None:
        """A file's match changed (a lookup found it, or the owner picked): rebuild its title in place."""
        key = folders_mod.item_key(folders_mod.file_id(path))
        old = self.items.get(key)
        root = old.extra.get("root", "") if old else next(
            (r for r in self.store.settings.media_folders if path.startswith(r.rstrip("/") + "/")), "")
        found = folders_mod.identify(Path(path), root, self.store.settings.file_matches,
                                     {path: hit} if (hit := self.store.lookup(path)) else {})
        new = folders_mod.to_item(Path(path), found, root)
        new.extra["library"] = Path(root or "Folders").name
        if old:
            new.files = old.files
        # and the other episodes a file holding several has (S01E01-E02), each a title of its own
        for k in self._more_episodes(key):
            del self.items[k]
        self.items[key] = new
        first = found.get("episode")
        if found.get("kind") == "episode" and isinstance(first, int):
            for n in range(first + 1, folders_mod.last_episode(Path(path).stem, first) + 1):
                more = folders_mod.to_item(Path(path), found, root, n)
                more.extra["library"] = new.extra["library"]
                self.items[more.rating_key] = more
        self._match_revision += 1
        self._title_groups = None

    def own_sidecars(self, item: PlexItem) -> list[Path]:
        """Our subtitle files beside a title's videos, in either track's code."""
        return [p for video in self.local_videos(item) for lang in self._all_codes(video)
                if self._owned(p := video.with_name(f"{video.stem}.{lang}.srt"))]

    def _remove_own(self, path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            if not path.parent.is_dir():
                return  # its folder was renamed this moment: the file is in the new one, and must still be known as ours
        self._change_receipt(self._receipt(path), None)

    def edited_files(self, item: PlexItem) -> list[Path]:
        """Facts files beside this title that Factrack wrote and their owner has changed since."""
        out = []
        for video in self.local_videos(item):
            for code in self._all_codes(video):
                path = video.with_name(f"{video.stem}.{code}.srt")
                try:
                    if (path.is_file() and not path.is_symlink() and self._noted(path)
                            and not self._owned(path)):
                        out.append(path)
                except OSError:
                    continue
        return out

    def unedit(self, key: str) -> dict:
        """Give a title Factrack's own facts again in place of files edited by hand. Each edited file is kept, once,
        in the settings folder (edited-files/), so pressing the button never loses someone's work."""
        item = self.items[key]
        keep = self.store.root / "edited-files"
        with self._sidecar_lock:
            for path in self.edited_files(item):
                keep.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, keep / f"{hashlib.sha256(str(path).encode()).hexdigest()[:8]}-{path.name}")
                self._remove_own(path)
        return self.send(key)

    def drop_sidecars(self, item: PlexItem) -> int:
        """Remove our subtitle files beside a title (they hold another title's notes). Another title sharing the file
        (the other episode of a double episode) has its own notes written again."""
        with self._sidecar_lock:
            gone = self.own_sidecars(item)
            for p in gone:
                self._remove_own(p)
        if gone:
            for k, other in self.titles_with(item.files):
                if (k != item.rating_key and other.track_key
                        and self.store.get_state(k).get("status") in ("ready", "empty")):
                    self.enqueue(k, "community")
        return len(gone)

    def _match_changed(self, key: str, item: PlexItem) -> None:
        """The title was matched again in Plex, Jellyfin or Emby (Fix Match, Identify): the files beside it held the
        notes of the title it was before, and kept showing them. They go, and it starts again as the title it is."""
        was = self.store.get_state(key).get("track_key")
        removed = self.drop_sidecars(item)
        log.info("%s: now matched as %s (was %s); %d old subtitle file%s removed", item.label, item.track_key, was,
                 removed, "" if removed == 1 else "s")
        self.store.set_state(key, status="new", message=f"Matched to another title in {item.app}; getting its facts.",
                             track_key=None, notes=0, origin=None, sidecar=None, community_ids=[], community_print="")
        self.enqueue(key, "new")

    def _clear_left_behind(self, items: dict[str, PlexItem]) -> None:
        """A title that is no longer in the library, whose video is gone from a folder that is still there (renamed
        or deleted in a media folder, removed from the media app): our subtitle files beside it are left over, with
        no video to play them with. Ours go; anyone else's stay. A folder that isn't there (a share not mounted, a
        folder moved with everything in it) is never touched."""
        removed, done = 0, []
        kind = lambda key: "files" if key.startswith("file-") else key.split("-", 1)[0] if key.startswith(  # noqa: E731
            ("jellyfin-", "emby-")) else "plex"
        holds: dict[tuple, list[PlexItem]] = {}
        for key, it in items.items():
            if it.track_key:
                holds.setdefault((kind(key), it.track_key), []).append(it)
        for stored, st in list(self.store.state.items()):
            key = stored.partition(":")[2] if stored.startswith("@") else stored
            if (key in items or stored != self.store.state_key(key) or not isinstance(st, dict)
                    or not st.get("sidecar") or not isinstance(st.get("files"), list)):
                continue
            source = kind(key)
            old = PlexItem(key, "", None, "movie", [f for f in st["files"] if isinstance(f, str)], source=source)
            videos = self._mapped(old)
            if videos and source != "files" and not any(v.exists() or v.parent.is_dir() for v in videos):
                # Radarr renamed the folder and put another file in it, in one go: Jellyfin and Emby list that as a
                # title never seen. Our files came along to the new folder under the old video's name, for good.
                now = holds.get((source, st.get("track_key"))) or []
                if len(now) == 1:
                    self._clear_beside_gone(key, now[0], old.files)
                continue
            # A title with several versions that comes back under another id (the version Jellyfin named it by was
            # renamed or deleted) leaves the ones still there to that title: only those that are gone are cleared.
            videos = [v for v in videos if not v.exists()]
            if not videos or not all(v.parent.is_dir() for v in videos):
                continue
            with self._sidecar_lock:
                for video in videos:
                    for code in self._all_codes(video):
                        p = video.with_name(f"{video.stem}.{code}.srt")
                        try:
                            if self._owned(p):
                                self._remove_own(p)
                                removed += 1
                        except OSError as e:  # a read-only folder: never a reason to fail the scan
                            log.warning("Couldn't remove %s: %s", p, e)
            done.append(key)
        if done:
            # (which videos it had stays known: one that comes back under another name is the same title again)
            self.store.set_states({key: {"sidecar": None} for key in done})
        if removed:
            log.info("Removed %d subtitle file%s left beside videos that are gone", removed, "" if removed == 1 else "s")

    def _all_codes(self, video: Path | None = None) -> list[str]:
        """Every code a file of ours can be under: the two tracks' codes now, and the ones they had before. With
        Jellyfin or Emby, also each code with a track name before it (_track_codes). Beside a `video`: those its name
        leaves room for (asking for a file with a longer name is an error, not a no)."""
        s = self.store.settings
        codes = [c for c in dict.fromkeys([s.sub_lang, s.sub_combined_lang, *s.sub_codes_past])
                 if isinstance(c, str) and re.fullmatch(r"[a-z]{2,3}", c)]
        codes += [f"{name}.{c}" for c in codes for name in (FACTS_NAME, BOTH_NAME)] if s.sub_names_used else []
        return [c for c in codes if video is None or _name_fits(video, c)]

    def _track_codes(self, item: PlexItem | None, video: Path | None = None) -> tuple[str, str]:
        """What goes between the video's name and .srt for the facts track and the dialogue + facts one. Jellyfin
        shows a word placed before the language as the track's name, and Emby shows it under the track; Plex has no
        way to name one. Beside a `video` whose own name leaves no room for that word, the track goes without it."""
        s = self.store.settings
        if item is None or item.source not in ("jellyfin", "emby"):
            return s.sub_lang, s.sub_combined_lang
        return tuple(named if video is None or _name_fits(video, named) else code for named, code in (
            (f"{FACTS_NAME}.{s.sub_lang}", s.sub_lang), (f"{BOTH_NAME}.{s.sub_combined_lang}", s.sub_combined_lang)))

    def _retired_codes(self, item: PlexItem | None = None, video: Path | None = None) -> list[str]:
        """Codes no file of ours belongs under now: earlier codes, and the dialogue + facts track's while it's off."""
        facts, both = self._track_codes(item, video)
        now = {facts} | ({both} if self.store.settings.sub_combined else set())
        return [c for c in self._all_codes(video) if c not in now]

    def _retire_old_files(self, item: PlexItem, previous: dict | None = None) -> int:
        """Remove a title's files of ours under codes no longer used. A title whose files can't be written again
        (it lost its dialogue subtitles) kept them under the old code for good, beside nothing that says so: those
        move to the code now used (`previous`: the settings before the change), since they are still timed right."""
        removed = 0
        state = self.store.get_state(item.rating_key)
        if not self._retired_codes(item) or state.get("after_viewing"):
            return 0
        unwritten = state.get("status") == "no-subs"
        if unwritten and "." in self._track_codes(item)[0] and not self.store.settings.sub_names_used:
            self.store.update_settings(sub_names_used=True)  # as write_sidecar: so they are found again as ours
        try:
            videos = self.local_videos(item)
        except OSError:
            return 0
        with self._sidecar_lock:
            for video in videos:
                moves = self._new_code_for(item, previous, video) if unwritten else {}
                for code in self._retired_codes(item, video):
                    try:
                        if self._owned(p := video.with_name(f"{video.stem}.{code}.srt")):
                            if code not in moves or not self._move_own(p, video, moves[code]):
                                self._remove_own(p)
                            removed += 1
                    except OSError as e:
                        log.warning("Couldn't remove %s: %s", p, e)
        return removed

    def _move_own(self, path: Path, video: Path, code: str) -> bool:
        """A file of ours put under the code used now, as it is. False when there is one there already."""
        to = video.with_name(f"{video.stem}.{code}.srt")
        if to.exists() or to.is_symlink():
            return False
        self._write_receipt(to, self._receipt(path).read_text())
        path.rename(to)
        self._change_receipt(self._receipt(path), None)
        return True

    def _new_code_for(self, item: PlexItem, previous: dict | None, video: Path) -> dict[str, str]:
        """What a file of ours under an earlier code is called now: facts stay facts, dialogue + facts the same."""
        s = self.store.settings
        facts, both = self._track_codes(item, video)
        was = previous or {}
        out = {}
        for now, name, codes in ((facts, FACTS_NAME, (s.sub_lang, was.get("sub_lang"))),
                                 (both, BOTH_NAME, (s.sub_combined_lang, was.get("sub_combined_lang")))):
            if now == both and not s.sub_combined:
                continue
            for code in codes:
                if code:
                    out.update({c: now for c in (code, f"{name}.{code}") if _name_fits(video, c)})
        return out

    def _clear_strays(self, strays: list[Path]) -> None:
        """In the media folders: a fact file of ours whose video is no longer beside it (the video was renamed or
        deleted) plays with nothing, and stayed there for good. Ours go; anyone else's stay."""
        removed = 0
        with self._sidecar_lock:
            for p in strays:
                try:
                    if self._owned(p):
                        self._remove_own(p)
                        removed += 1
                except OSError as e:  # a read-only folder: never a reason to fail the scan
                    log.warning("Couldn't remove %s: %s", p, e)
        if removed:
            log.info("Removed %d subtitle file%s left beside videos that are gone", removed, "" if removed == 1 else "s")

    def _clear_extras(self, extras: list[Path]) -> None:
        """Before 0.4.8 a trailer or other extra beside a film (Heat (1995)-trailer.mkv) was taken for another copy of
        the film, and got the film's notes in a subtitle file beside it. Ours go; anyone else's stay."""
        s = self.store.settings
        removed = 0
        with self._sidecar_lock:
            for video in extras:
                for code in [c for c in dict.fromkeys((s.sub_lang, s.sub_combined_lang)) if c]:
                    p = video.with_name(f"{video.stem}.{code}.srt")
                    try:
                        if p.exists() and self._owned(p):
                            self._remove_own(p)
                            removed += 1
                    except OSError as e:  # a read-only folder: never a reason to fail the scan
                        log.warning("Couldn't remove %s: %s", p, e)
        if removed:
            log.info("Removed %d subtitle file%s beside trailers and other extras (they aren't the film)", removed,
                     "" if removed == 1 else "s")

    def _adopt_states(self, items: dict[str, PlexItem]) -> None:
        """A title removed from the media app and added again comes back under a new id, with the same video file
        and our files still beside it. What was known of it goes with the file: without that, nothing said which
        title those files' facts were for, so a Fix Match made later left the old title's facts showing."""
        kind = lambda key: key.split("-", 1)[0] if key.startswith(("jellyfin-", "emby-", "file-")) else "plex"  # noqa: E731
        self._adopt_renamed(items)
        fresh = {(kind(key), tuple(sorted(it.files))): key for key, it in items.items()
                 if it.files and not key.startswith("file-") and not self.store.get_state(key)}
        if not fresh:
            return
        for stored, st in list(self.store.state.items()):
            key = stored.partition(":")[2] if stored.startswith("@") else stored
            if (key in items or stored != self.store.state_key(key) or not isinstance(st, dict)
                    or not isinstance(st.get("files"), list) or st.get("status") in ("queued", "working")):
                continue
            new = fresh.pop((kind(key), tuple(sorted(f for f in st["files"] if isinstance(f, str)))), None)
            if new:
                self.store.move_state(key, new)

    def _adopt_renamed(self, items: dict[str, PlexItem]) -> None:
        """In media folders a title is known by its video's path, so a video replaced under a new name (Radarr or
        Sonarr upgraded it) or whose folder was renamed came back as a title never seen: its facts were gone until
        the next scheduled check, and for good with that check off. What was known of it goes to the new name when
        that is plainly the same title: the same match, the old video gone, and the new one in the same folder or
        under the same file name. The scan then writes its facts beside the new video (never the AI)."""
        part = lambda key: key[len("file-"):].partition("-e")[2]  # noqa: E731  (a later episode in S01E01-E02)
        # A second copy added beside a film, or one of two removed, changes which video comes first, and the id
        # with it. The entry under the other id is the same title's: the one worked on last is kept, under the id
        # it has now. Left behind, it came back when the copies changed again and said Ready with no files.
        holds = {(f, part(key)): key for key, it in items.items() if key.startswith("file-") and it.track_key
                 for f in it.files}
        for key, st in list(self.store.state.items()):
            if (not key.startswith("file-") or key in items or not isinstance(st, dict)
                    or not isinstance(st.get("files"), list) or st.get("status") in ("queued", "working")):
                continue
            now = {holds.get((f, part(key))) for f in st["files"] if isinstance(f, str)} - {None}
            new = now.pop() if len(now) == 1 else None
            if not new or items[new].track_key != st.get("track_key"):
                continue
            has = self.store.get_state(new)
            if has.get("status") in ("queued", "working"):
                continue
            stamp = lambda x: x.get("started") if isinstance(x.get("started"), (int, float)) else 0  # noqa: E731
            if not has or stamp(st) > stamp(has):
                self.store.move_state(key, new)
            else:
                self.store.drop_state(key)
        fresh: dict[tuple, list[str]] = {}
        for key, it in items.items():
            if key.startswith("file-") and it.files and it.track_key and not self.store.get_state(key):
                fresh.setdefault((it.track_key, part(key)), []).append(key)
        if not fresh:
            return
        gone: dict[tuple, list[str]] = {}
        for key, st in list(self.store.state.items()):
            # (ready, or worked on just as its video changed: an error, with the files it had written before)
            if (not key.startswith("file-") or key in items or not isinstance(st, dict)
                    or not isinstance(st.get("files"), list) or not (st.get("status") in ("ready", "empty") or (
                        st.get("sidecar") and st.get("status") in ("no-subs", "error")))):
                continue
            files = [f for f in st["files"] if isinstance(f, str)]
            if files and (st.get("track_key"), part(key)) in fresh and not any(os.path.lexists(f) for f in files):
                gone.setdefault((st["track_key"], part(key)), []).append(key)
        for which, olds in gone.items():
            news = fresh[which]
            if len(olds) != 1 or len(news) != 1:
                continue  # two copies of a title in different places: no telling which became which
            before = [Path(f) for f in self.store.state[olds[0]]["files"] if isinstance(f, str)]
            now = [Path(f) for f in items[news[0]].files]
            if any(a.parent == b.parent or a.name == b.name for a in before for b in now):
                self.store.move_state(olds[0], news[0])

    def _clear_beside_gone(self, key: str, item: PlexItem, before: list[str]) -> None:
        """Our files beside the videos a title had before and has no more, where the video is gone, or is one the
        title still has under another path (see _led_to)."""
        old = PlexItem(key, item.title, item.year, item.kind, [f for f in before if f not in item.files],
                       source=item.source)
        # (and Plex's own optimized copies, which a trivia file was written beside before 0.4.9)
        gone = [p for p in self._mapped(old) if not p.exists() or optimized_copy(str(p))] + self._led_to(old, item)
        # Its folder renamed in the same go (Radarr and Sonarr rename files and folders together): our files under
        # the old name came along to where the title's videos are now, and nothing looked for them there.
        here = {p.parent for p in self._mapped(item)}
        came_along = [folder / video.name for video in gone if not video.parent.is_dir() for folder in here
                      if not any((folder / (video.stem + ext)).exists() for ext in VIDEO_EXTS)]
        with self._sidecar_lock:
            for video in gone + came_along:
                for code in self._all_codes(video):
                    try:
                        if self._owned(p := video.with_name(f"{video.stem}.{code}.srt")):
                            self._remove_own(p)
                    except OSError as e:
                        log.warning("Couldn't remove %s: %s", p, e)
            # A file edited by hand came along with its folder: still a file of ours that its owner changed. Not
            # knowing it, the title showed an error and advised other subtitle codes.
            for video in gone:
                for new in [folder / video.name for folder in here if not video.parent.is_dir()]:
                    for code in self._all_codes(video):
                        was, now = (self._receipt(v.with_name(f"{v.stem}.{code}.srt")) for v in (video, new))
                        path = new.with_name(f"{new.stem}.{code}.srt")
                        # (not one just as Factrack wrote it, by a later record from another folder it was in)
                        if was.is_file() and not now.exists() and path.is_file() and not self._owned(path):
                            self._change_receipt(now, was.read_text())

    def _led_to(self, old: PlexItem, item: PlexItem) -> list[Path]:
        """Videos the title's own videos are links to. Before 0.7, facts for a Jellyfin 10.11 library made of links
        were written beside those, where Jellyfin never looks. Not one that is a title's own video too."""
        held = getattr(self, "_held", None)
        if held is None or held[0] is not self.items:
            held = self._held = (self.items, {f for i in list(self.items.values()) for f in i.files})
        was = [p for f, p in zip(old.files, self._mapped(old)) if f not in held[1] and p.is_file()]
        if not was:
            return []
        now = {p.resolve(): p.parent.resolve() for p in self.local_videos(item)}
        return [p for p in was if now.get(p.resolve(), p.parent.resolve()) != p.parent.resolve()]

    def _files_changed(self, key: str, item: PlexItem, before: list[str]) -> None:
        """The title's video file changed (Radarr or Sonarr upgraded it to a new file name): the new file has no notes
        yet, and our files beside the old one, if it's gone, are left over. Its notes are written again (never the AI)."""
        self._clear_beside_gone(key, item, before)
        log.info("%s: its video file changed; writing its notes again", item.label)
        self.store.set_state(key, files=list(item.files))
        self.enqueue(key, "community")

    def lookup_state(self, item: PlexItem) -> str | None:
        """For a file with no title yet: "searching" while its name is being looked up, "not-found" after."""
        if item.source != "files" or item.track_key or not item.files:
            return None
        with self._lookup_lock:
            todo = self._lookup_todo
            now = (len(todo), todo[0]["path"], todo[-1]["path"]) if todo else ()
            if self._lookup_paths[0] != now:  # the Library asks this for every title, with thousands still to look up
                self._lookup_paths = now, {t["path"] for t in todo}
            if any(f in self._lookup_paths[1] for f in item.files):
                return "searching"
        return "not-found" if any(self.store.lookup(f) is not None for f in item.files) else "searching" if (
            self._lookup_thread and self._lookup_thread.is_alive()) else "not-found"

    def looking_up(self) -> int:
        """How many titles in the library are still having their names looked up."""
        with self._lookup_lock:
            todo = {t["path"] for t in self._lookup_todo}
            busy = bool(self._lookup_thread and self._lookup_thread.is_alive())
        if not todo and not busy:
            return 0
        done = self.store.lookups()  # (the one being asked about is in neither list)
        return sum(1 for it in list(self.items.values()) if it.source == "files" and not it.track_key and it.files
                   and (any(f in todo for f in it.files) or busy and not any(f in done for f in it.files)))

    def show_files(self, item: PlexItem) -> tuple[Path | None, str, list[str]]:
        """For an episode in a media folder: its show's folder, what the files there call the show, and the other
        episodes of it. No folder when it can't be told apart from other shows."""
        root = item.extra.get("root") or ""
        if item.source != "files" or item.kind != "episode" or not item.files or not root:
            return None, "", []
        home = folders_mod.show_home(Path(item.files[0]), root)
        name = folders_mod.called(item.files[0], root)
        if home is None or not name:
            return None, "", []
        others = [k for k, it in list(self.items.items()) if it.source == "files" and it.kind == "episode" and it.files
                  and it.files[0] != item.files[0] and home in Path(it.files[0]).parents
                  and folders_mod.called(it.files[0], root) == name]
        return home, name, others

    def match_file(self, key: str, track_key: str | None, title: str | None = None, year: int | None = None,
                   show: bool = False) -> PlexItem:
        """The owner says which title a file is (or, with no track_key, to go back to guessing from its name). With
        `show`, every episode of its show in that folder is, also those added later: The Office took one Fix match
        for each of its 200 episodes."""
        item = self.items[key]
        if item.source != "files":
            raise ValueError(f"Fix this title's match in {item.app}")
        if track_key and not folders_mod.from_key(track_key):
            raise ValueError("That isn't a title Factrack knows how to find")
        first = self.items.get(re.sub(r"^(file-[0-9a-f]+)-e\d+$", r"\1", key))
        wanted = int(track_key.rpartition("e")[2]) if track_key and track_key.startswith("tv/") else None
        if track_key and first is not None and first is not item and item.episode is not None and first.episode is not None:
            # a later episode of a file holding several (S01E01-E02): the pick is kept for the file, by its first one
            show_part, _, number = track_key.rpartition("e")
            track_key = f"{show_part}e{max(0, int(number) - (item.episode - first.episode)):02}"
        matches = dict(self.store.settings.file_matches)
        home, name, others = self.show_files(item)
        whole = home is not None and (show if track_key else str(home) in matches and (
            show or not any(f in matches for f in item.files)))
        if whole and track_key:
            matches[str(home)] = {"show": track_key.split("/")[1], "called": name, "title": title or "", "year": year}
        elif whole:
            matches.pop(str(home))
        for f in item.files:
            if track_key:
                matches[f] = {"key": track_key, "title": title or "", "year": year}
                try:  # so the pick follows the file when its folder is renamed or moved (folders.follow_moves)
                    matches[f]["size"] = Path(f).stat().st_size
                except OSError:
                    pass
            else:
                matches.pop(f, None)
        self.store.update_settings(file_matches=matches)
        self.drop_sidecars(item)  # they hold the notes of the title it was taken for
        # every other title this changes: the other episodes in the same file, and with `show` the rest of the show
        rest = set(others) if whole else set()
        others = [k for k, it in list(self.items.items()) if k != key and it.source == "files" and it.files
                  and (k in rest or it.files[0] == item.files[0])]
        before = {k: self.items[k].track_key for k in others}
        for path in dict.fromkeys([item.files[0]] + [self.items[k].files[0] for k in others]):
            self._refresh_file(path)
        if key not in self.items:
            # The second episode in a file, and the file turned out to hold others (S02E05-E06, named S01E01-E02): each
            # is a title of its own, under another key. This one is the one that was picked.
            now = [it for it in list(self.items.values()) if it.files and it.files[0] == item.files[0]]
            key = next((it for it in now if track_key and it.kind == "episode" and it.episode == wanted), now[0]).rating_key
        fresh = dict(status="new", origin=None, track_key=None, notes=0, sidecar=None, community_ids=[], community_print="")
        self.store.set_state(key, message="Matched by hand. Press Get facts.", **fresh)
        for k in others:
            it = self.items.get(k)
            if it is None or it.track_key == before[k] or self.store.get_state(k).get("status") in ("queued", "working"):
                continue  # (one being worked on: the next scan sees it became another title)
            self.drop_sidecars(it)
            self.store.set_state(k, message="Matched by hand with its show.", **fresh)
            if it.track_key:
                self.enqueue(k, "new")
        return self.items[key]

    def file_hash(self, path: str) -> str:
        """The OpenSubtitles hash of a file (SPEC Appendix D), remembered while the file doesn't change."""
        st = Path(path).stat()
        cache = getattr(self, "_hashes", None)
        if cache is None:
            cache = self._hashes = {}
        sig = (path, st.st_size, st.st_mtime_ns)
        if sig not in cache:
            cache[sig] = folders_mod.fk.file_hash(path)[0]
        return cache[sig]

    def _mapped(self, item: PlexItem) -> list[Path]:
        return [Path(f) if item.source == "files" else map_path(f, self.store.settings.path_mappings)
                for f in item.files]

    def local_videos(self, item: PlexItem) -> list[Path]:
        """Every version of the title (e.g. a 4K and a 1080p file) that this container can see. A DVD or Blu-ray
        folder (Jellyfin and Emby list one as a title) is left out: no player reads a subtitle file beside it."""
        return [p for p in self._mapped(item) if p.is_file()]

    def plex_version(self, item: PlexItem, version: int) -> Path | None:
        return self.media_version(item, version)

    def media_version(self, item: PlexItem, version: int) -> Path | None:
        """Resolve the scanned version slot before filtering files that cannot be read here."""
        versions = item.extra.get("server_versions" if item.source in SERVER_KINDS else "plex_versions")
        if versions is None and len(item.files) == 1:
            versions = [item.files]
        if not isinstance(versions, list) or not 0 <= version < len(versions):
            return None
        files = versions[version]
        if not isinstance(files, list) or not files or any(f not in item.files for f in files):
            return None
        mapped = [map_path(f, self.store.settings.path_mappings) for f in files]
        if not all(p.is_file() for p in mapped):
            return None
        # A split movie must be timed from its first part, with the whole stack available.
        if self.parts_of(mapped[0], item.rating_key) != mapped:
            return None
        return mapped[0]

    def _ours(self, path: Path) -> bool:
        """A subtitle file this server wrote, whatever it's called (a combined track coded "eng" is still ours)."""
        return self._receipt(path).exists() or self._owned(path)

    def scheduled_no_subs_same(self, key: str, item: PlexItem) -> bool:
        """In media folders, subtitles can only come as a file beside the video or inside a new video file. With
        neither changed since no subtitles were found, looking again finds none: every scheduled check read every
        such video again, one after another, which on a large library held everything else up for a long time."""
        if self.store.settings.ai_provider == "none" and self._nothing_known(item.track_key):
            return False  # the community couldn't be asked then, and has nothing: it says that, not "add subtitles"
        stamp = self.store.get_state(key).get("nosubs_stamp")
        if not stamp or self._no_subs_stamp(item) != stamp:
            return False
        if item.source == "files":
            return True
        # Plex, Jellyfin and Emby can download subtitles of their own, kept away from the video: one small question
        # to the media server, in place of reading the whole video again. No answer: look the full way, as before.
        try:
            if item.source == "plex":
                srv = self.plex()
                try:
                    return not plex_subtitle_streams(srv.item(item.rating_key))
                finally:
                    srv.client.close()
            srv = self.media_server(item.source)
            try:
                return not srv.subtitle_streams(srv.item(item.extra.get("id") or ""))
            finally:
                srv.client.close()
        except Exception:
            return False

    def _no_subs_stamp(self, item: PlexItem) -> str | None:
        """The files as they are, and this version: a later version may read subtitles this one can't."""
        from .logs import version
        stamp = self._stamp_read(item.rating_key, item)
        return f"{version()} {stamp}" if stamp != "unseen" else None

    def _stamp_read(self, key: str, item: PlexItem) -> str:
        """copy_stamp as it was when the title's job began. Finding its subtitles can take minutes, and what came or
        changed meanwhile wasn't read: noted as read, a subtitle file Bazarr saved in those minutes was never noticed,
        and a video that was still being copied kept the facts of its first half. "unseen" for a title that had a
        file missing just then (one part of a film being replaced): never the same as what is there next."""
        return (self._stamps[key] if key in self._stamps else self.copy_stamp(item)) or "unseen"

    def _still_changing(self, key: str, item: PlexItem) -> bool:
        """The title's files changed while they were read, or were saved within the last minute (a video being copied
        here; a network share can show its size late)."""
        def saved(video: Path) -> float:
            try:
                return abs(time.time() - video.stat().st_mtime)
            except OSError:
                return float("inf")
        return (key in self._stamps and self.copy_stamp(item) not in (None, self._stamps[key])
                or min(map(saved, self._mapped(item)), default=float("inf")) < 60)

    SUB_FOLDERS = ("subs", "subtitles", "Subs", "Subtitles")

    @staticmethod
    def _names_in(folder: Path) -> list[str] | None:
        try:
            return os.listdir(folder)
        except OSError:
            return None

    def copy_stamp(self, item: PlexItem, names_in=None) -> str | None:
        """What a title's notes were fitted to: each video file (its size and time) and the subtitle files beside it
        and in its Subs folder, other than ours. None while a video can't be seen (a sleeping share): nothing to
        compare then. `names_in` lists a folder; a check of the whole library passes one that remembers."""
        seen = []
        for video in self._mapped(item):
            try:
                st = video.stat()
            except OSError:
                return None
            if not stat.S_ISREG(st.st_mode):  # a DVD or Blu-ray folder gets no notes
                continue
            seen.append((str(video), st.st_size, st.st_mtime_ns))
            # Only names and file times, never contents: this runs over a whole library on each scheduled check. The
            # folder is read once and only what it lists is asked for: over a network share every question is a trip.
            names = (names_in or self._names_in)(video.parent)
            subs = [video.parent / n for n in names or () if n.startswith(f"{video.stem}.")]
            lower = None if names is None else {n.lower() for n in names}
            for name in self.SUB_FOLDERS:
                if lower is not None and name.lower() not in lower:
                    continue
                for folder in (video.parent / name / video.stem, video.parent / name):
                    if folder.is_dir():
                        subs += folder.iterdir()
            for sub in subs:
                if sub.suffix.lower() not in (".srt", ".ass", ".ssa", ".vtt") or sub.name.startswith(".") \
                        or self._receipt(sub).exists():  # our own files change when we write them
                    continue
                try:
                    st = sub.stat()
                except OSError:
                    continue
                seen.append((str(sub), st.st_size, st.st_mtime_ns))
        if not seen:
            return None
        return hashlib.sha256(repr(sorted(seen)).encode("utf-8", "surrogateescape")).hexdigest()[:20]

    def names_once(self):
        """What folders hold, for one check of the whole library (see copy_stamp): it comes to a season's folder once
        for each of its episodes, one after the other, and this lists it once for them."""
        at, last, names = 0.0, None, None

        def names_in(folder: Path) -> list[str] | None:
            nonlocal at, last, names
            if last != folder or time.monotonic() - at > 2:
                at, last, names = time.monotonic(), folder, self._names_in(folder)
            return names
        return names_in

    def copy_changed(self, key: str, item: PlexItem, names_in=None) -> bool:
        """The title's video or its subtitles changed since its notes were fitted, under the same names: a better copy
        saved over the old one (Radarr or Sonarr keeping the file name), or subtitles Bazarr replaced or re-synced.
        Its notes stayed timed to what was there before. A title written before this was noted only notes it now."""
        now = self.copy_stamp(item, names_in)
        if now is None:
            return False
        was = self.store.get_state(key).get("stamp")
        if was is None:
            self.store.set_state(key, stamp=now)
            return False
        if was != now:
            log.info("%s: its video or subtitle files changed; fitting its notes again", item.label)
        elif "copies" not in self.store.get_state(key):  # written before 0.7, and still the same video
            if self._timed_by_nothing(self.store.get_state(key)) or len(self.local_videos(item)) > 1:
                log.info("%s: a copy of it may have facts with no subtitles to time them to; looking again", item.label)
                return True
            self.store.set_state(key, copies=self._copies(item))
        return was != now

    # The choices that decide what a title's files hold and what they are called.
    LOOK = ("notes_source", "notes_categories", "notes_spoilers", "notes_set", "notes_level", "notes_lang", "sub_prefix",
            "sub_lang", "sub_combined", "sub_combined_lang", "community_enabled")

    def _look(self) -> str:
        choices = [getattr(self.store.settings, k) for k in self.LOOK]
        return hashlib.sha256(json.dumps(choices, default=str).encode()).hexdigest()[:12]

    def looks_old(self, key: str) -> bool:
        """Were this title's files written under other display settings? A change is written to the titles of the media
        server in use only: back at the one used before, its titles kept the old Amount for good."""
        state = self.store.get_state(key)
        return bool(state.get("look")) and state["look"] != self._look() and not state.get("after_viewing")

    def written_elsewhere(self, key: str, item: PlexItem) -> bool:
        """Back to a media server, or to media folders, used before: the title still says what it showed then, but its
        files have since been written for the other one, under that one's names, or cleared. None of ours is where it
        belongs now, so it said "Showing 12 facts" for good beside a video without any."""
        state = self.store.get_state(key)
        if state.get("status") not in ("ready", "empty") or not item.track_key or state.get("after_viewing"):
            return False
        if state.get("wrote") == (now := self._written(item)):  # (also when a file edited by hand kept the rest away)
            return False
        videos = self._mapped(item)
        if videos and not any(
                self._receipt(v.with_name(f"{v.stem}.{self._track_codes(item, v)[0]}.srt")).is_file() for v in videos):
            return True
        if not state.get("wrote"):
            return False
        # Under the same names, for what the other one took this video for: a film picked with Fix match in media
        # folders showed the other film's facts once Plex had been used. Two titles of one library can also share a
        # file (S01E01-E02), and the one written last wrote for both.
        return not any(self.store.get_state(k).get("wrote") == now for k, _ in self.titles_with(item.files) if k != key)

    def _written(self, item: PlexItem) -> str:
        """What Factrack last wrote beside a title's videos, told by its receipts."""
        said = []
        for video in self._mapped(item):
            for code in self._track_codes(item, video):
                try:
                    said.append(self._receipt(video.with_name(f"{video.stem}.{code}.srt")).read_bytes())
                except OSError:
                    said.append(b"")
        return hashlib.sha256(b"|".join(said)).hexdigest()[:16]

    def file_deleted(self, key: str, item: PlexItem) -> bool:
        """A subtitle file written beside this title is no longer there, though its video is: a cleanup tool took it,
        or a restored backup didn't have it. The title went on saying it shows facts. Written again once: whoever
        deletes it a second time doesn't want it."""
        if self.store.get_state(key).get("put_back"):
            return False
        for video in self.local_videos(item):
            for code in self._track_codes(item, video):
                path = video.with_name(f"{video.stem}.{code}.srt")
                if self._receipt(path).is_file() and not path.exists():
                    log.info("%s: its subtitle file was deleted; writing it again", item.label)
                    return True
        return False

    def disc_folder(self, item: PlexItem) -> bool:
        """The title is a DVD or Blu-ray folder this container can see, and no single video file."""
        return not self.local_videos(item) and any(p.is_dir() for p in self._mapped(item))

    def no_video_message(self, item: PlexItem) -> str:
        """Why a title has no video file this container can use."""
        if self.disc_folder(item):
            return ("This copy is a DVD or Blu-ray folder (VIDEO_TS or BDMV). Players can't show subtitle files "
                    "with a disc folder; a single video file such as an MKV gets facts.")
        for p in self._mapped(item):  # its folder is there, so the folder mappings are right
            try:
                if p.is_symlink():
                    to = os.path.normpath(p.parent / os.readlink(p))
                    return f"{LINKED_AWAY}{to}, which Factrack can't see. {LINK_HELP}"
            except OSError:
                continue
        for root in self.store.settings.media_roots:
            if not_mounted(root):
                return f"{NO_VIDEO} {mount_help(root)}"
        return NO_VIDEO

    def write_trouble(self, sample: int = 24) -> str | None:
        """What stops facts from reaching this library, said before the first title is tried: nothing mounted where the
        media should be, or folders Factrack may not write in. A few titles spread over the library are looked at."""
        s = self.store.settings
        items = list(self.items.values())
        if not items:
            return next((mount_help(r) for r in s.media_roots if not_mounted(r)), None)
        step, looked = max(1, len(items) // sample), set()
        for item in items[::step][:sample]:
            for video in self.local_videos(item)[:1]:
                if video.parent not in looked:
                    looked.add(video.parent)
                    if (e := cannot_write(video.parent, sure=True)):
                        return disk_trouble(e) or f"Can't write in {video.parent}: {e.strerror}"
        return None if looked else next((mount_help(r) for r in s.media_roots if not_mounted(r)), None)

    APP_SLOW_S, APP_REST_S, TELL_S = 2, 60, 30

    def refresh_in_app(self, item: PlexItem, now: bool = False) -> bool:
        """Ask the media app to pick up the new subtitle files. Players reading plain folders find them anyway.
        False when the app didn't take the request: it shows the new files only after its own next scan, or once
        tell_apps got through. One that is very busy, or a computer that is off, took up to half a minute for each title
        of a long job: while others wait, such an app is left alone for a minute (unless `now`)."""
        began = time.monotonic()
        if not now and began < self._app_rests and (self._rendering or not self.queue.empty()):
            self._tell_later(item)
            return False
        try:
            if item.source == "plex":
                self.plex().refresh(item.rating_key)
            elif item.source in SERVER_KINDS:
                srv = self.media_server(item.source)
                try:
                    srv.refresh(item.extra.get("id") or item.rating_key.split("-", 1)[-1])
                finally:
                    srv.client.close()
        except Exception as e:  # noqa: BLE001 - only a nudge: the files are written either way
            log.warning("%s: couldn't ask %s to refresh: %s", item.label, item.app, e)
            self._tell_later(item)
            return False
        finally:
            ended = time.monotonic()
            self._app_rests = ended + self.APP_REST_S if ended - began > self.APP_SLOW_S else 0
        return True

    def _tell_later(self, item: PlexItem) -> None:
        if item.rating_key in self.items:
            self.store.set_state(item.rating_key, tell_app=True)

    def turn_on_in_plex(self, rating_key: str, track: str = "facts", whole_show: bool = False) -> dict:
        """Pick this title's facts track in Plex for the account signed in here, only when asked: Plex then shows it on
        every device of that account. `track`: "facts", "dialogue" (dialogue + facts) or "off"."""
        item = self.items[rating_key]
        if item.source != "plex":
            raise ValueError("Only Plex lets another program turn on a subtitle track.")
        s = self.store.settings
        if track not in ("facts", "dialogue", "off"):
            raise ValueError("track must be facts, dialogue or off")
        if track == "dialogue" and not s.sub_combined:
            raise ValueError("The dialogue + facts track is switched off in Settings > Display.")
        code = (s.sub_combined_lang if track == "dialogue" else s.sub_lang).lower()
        if track != "off" and code in ("en", "eng"):
            raise ValueError("Your facts track is marked as English in Settings > Display, so Factrack can't tell it from "
                             "the film's own subtitles in Plex. Pick it in your Plex app.")
        items = [item]
        if whole_show and item.kind == "episode" and item.track_key:
            items = [i for i in list(self.items.values()) if i.source == "plex" and i.kind == "episode" and i.track_key
                     and i.track_key.rsplit("/", 1)[0] == item.track_key.rsplit("/", 1)[0]
                     and self.store.get_state(i.rating_key).get("status") == "ready"]
        px = self.plex()
        done, waiting = 0, []
        for i in items:
            changed = False
            try:
                parts = own_subtitle_streams(px.item(i.rating_key), {code})
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 404 or len(items) == 1:
                    raise
                continue  # one episode left Plex since the last look: the others still get theirs
            for part, stream in parts:
                if track == "off" or stream is not None:
                    px.choose_subtitles(part, 0 if track == "off" else stream)
                    changed = True
            if changed:
                done += 1
            else:
                waiting.append(i)
        for i in waiting:  # the file is there but Plex hasn't looked yet
            self.refresh_in_app(i)
        return {"done": done, "waiting": len(waiting)}

    def local_video(self, item: PlexItem) -> Path | None:
        vids = self.local_videos(item)
        return vids[0] if vids else None

    # ---- AI ----
    def _llm_from_settings(self):
        s = self.store.settings
        if s.ai_provider == "none":
            return None
        if s.ai_provider == "anthropic":
            return llm_mod.AnthropicLLM(model=s.ai_model or llm_mod.DEFAULT_ANTHROPIC_MODEL,
                                        api_key=s.ai_api_key or None)
        if s.ai_provider == "gemini":  # Google's own address only: the key never goes anywhere else
            return llm_mod.GeminiLLM(model=s.ai_model or llm_mod.DEFAULT_GEMINI_MODEL, api_key=s.ai_api_key or None)
        base = s.ai_base_url or ("http://localhost:11434/v1" if s.ai_provider == "ollama" else "https://api.openai.com/v1")
        return llm_mod.OpenAICompatibleLLM(model=s.ai_model, base_url=base, api_key=s.ai_api_key or None)

    # ---- Community ----
    def community_sources(self) -> list[tuple[str, str]]:
        """(name, files URL) of every note repository to read, the default first."""
        s = self.store.settings
        out = []
        if s.community_enabled and s.community_url:
            out.append((s.community_repo or "community", s.community_url))
        for extra in s.community_extra or []:
            if isinstance(extra, dict) and extra.get("enabled", True) and extra.get("url"):
                out.append((shown(str(extra.get("name") or extra.get("repo") or extra["url"])), extra["url"]))
        return out

    GITHUB_HOSTS = ("raw.githubusercontent.com", "api.github.com", "github.com")

    def repo_headers(self, url: str) -> dict:
        """Auth for a private note repository: the GitHub token goes to GitHub hosts only, never anywhere else."""
        token = self.store.settings.github_token
        if token and httpx.URL(url).host in self.GITHUB_HOSTS and httpx.URL(url).scheme == "https":
            refused = self._token_refused
            if not refused or refused[0] != token or _gone(refused[1]) > self.TOKEN_REST_S:
                return {"Authorization": f"token {token}"}
        return {}

    # GitHub answers "404" for every file, public ones too, to a token it doesn't know (one that ran out, most often).
    # Read as "no facts for this title", that took the community's facts out of a whole library. So once GitHub says
    # it doesn't know the token, everything is read without it, and it's tried again now and then.
    TOKEN_REST_S = 3600

    def _refused(self, headers: dict) -> None:
        before, self._token_said = self._token_said, headers["Authorization"].partition(" ")[2]
        self._token_refused = (self._token_said, time.time())
        log.log(logging.DEBUG if before == self._token_said else logging.WARNING,  # (said once)
                "GitHub no longer accepts the GitHub token in Settings (it may have run out). Going on without it: "
                "only private fact collections need one")

    def github_token_works(self) -> bool:
        """Does GitHub know the token in Settings? True when there is none, or when GitHub can't be asked."""
        url = "https://api.github.com/rate_limit"  # (asking this costs nothing)
        self._token_refused = None
        headers = self.repo_headers(url)
        if headers:
            try:
                with self._repo_client() as c:
                    if c.get(url, headers=headers, timeout=10).status_code == 401:
                        self._refused(headers)
            except httpx.HTTPError:
                pass
        return self._token_refused is None

    @contextmanager
    def _repo_client(self):
        """The client repositories are read with, kept between titles. A new one for each file meant a new secure
        connection each time: about 0.3 s a title, against 0.03 s, and most of the time Get facts for every title took."""
        with self._repo_http_lock:
            if self._repo_http is None or self._repo_http[0] is not self.http_transport:
                self._repo_http = (self.http_transport, httpx.Client(
                    transport=self.http_transport, timeout=20, follow_redirects=True))
            client = self._repo_http[1]
        yield client

    def fetch_community(self, track_key: str, url: str | None = None) -> dict | None:
        """One repository's bundle for a title (the default repository unless `url` names another)."""
        if url is None:
            sources = self.community_sources()
            if not sources or sources[0][1] != self.store.settings.community_url:
                return None
            url = sources[0][1]
        listed = self.index_paths(url)
        if listed is not None and track_key not in listed:
            return None  # its index says it has nothing for this title: no request needed
        if self._repos_gone.get(url, 0) >= self.GONE_AFTER or _gone(self._odd.get((url, track_key), 0)) < self.MISSING_CACHE_S:
            raise CommunityOdd(f"{url} no longer has what it had")
        if self._repo_resting(url):
            raise CommunityDown(f"{url} didn't answer a moment ago; asking again shortly")
        try:
            with self._repo_client() as c:
                full = f"{url.rstrip('/')}/{track_key}/bundle.json"
                with c.stream("GET", self.read_url(full), headers=self.repo_headers(full)) as r:
                    if r.status_code == 404:
                        if url in self._repos_gone:  # is it this title that isn't there, or everything?
                            self._repos_gone[url] = self._repos_gone.get(url, 0) + 1
                            raise CommunityOdd(f"{url} no longer has what it had")
                        return None  # the repository has no notes for this title
                    if r.status_code != 200:
                        raise CommunityDown(f"{url} answered {r.status_code}")
                    body = bytearray()
                    for chunk in r.iter_bytes():  # a broken or hostile repository can't fill the memory
                        body += chunk
                        if len(body) > self.MAX_BUNDLE_BYTES:
                            log.warning("%s: bundle bigger than %d MB, ignored", full, self.MAX_BUNDLE_BYTES >> 20)
                            return None
            track = read_json(body, parse_float=fk_number)  # 1000.0 is the whole number 1000 (SPEC 11.1)
            if not is_bundle(track):
                raise ValueError("not a bundle")
            if url in self._repos_gone:
                self._repos_gone[url] = 0
        except httpx.HTTPError as e:
            self._repo_failed(url)
            raise CommunityDown(f"{url}: {e}") from e
        except CommunityOdd:
            raise
        except CommunityDown:
            self._repo_failed(url)
            raise
        except (ValueError, RecursionError) as e:
            # A sign-in page, a file cut short, or a format from after this version: not "no facts for this title",
            # which would take away the ones it has.
            self._odd[(url, track_key)] = time.time()
            raise CommunityOdd(f"{full} isn't something this version can read") from e
        return usable_bundle(track)

    GONE_AFTER = 20  # where an index used to be, so many titles in a row that aren't there mean nothing is
    REPO_REST_S = 60  # a repository that didn't answer is left alone this long (a pressed button tries at once)

    def _repo_failed(self, url: str) -> None:
        self._repo_down_until[url.rstrip("/")] = time.time() + self.REPO_REST_S

    def _repo_resting(self, url: str) -> bool:
        # (never longer than that: with no internet yet and the clock wrong as well, just after a server starts, setting
        # the clock back an hour left the community alone for that hour)
        return 0 < self._repo_down_until.get(url.rstrip("/"), 0) - time.time() <= self.REPO_REST_S

    # ---- Freshness: read a GitHub-published repository at its newest commit ----
    # raw.githubusercontent.com keeps a branch's files up to 5 minutes. A commit's files never change, so reading
    # them by commit is never stale: asking GitHub which commit the branch is on (a tiny request that costs nothing
    # when unchanged) is how new notes arrive within a minute or two of being published.
    HEAD_CHECK_S = 90  # 40 asks an hour: inside GitHub's 60 an hour for a server without a token
    _RAW = re.compile(r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/?$")

    def dist_commit(self, url: str) -> str | None:
        """The commit a GitHub-published repository's branch is on now (asked at most every HEAD_CHECK_S), or None
        for any other address or when GitHub can't say."""
        m = self._RAW.match(url)
        if not m:
            return None
        owner, repo, branch = m.groups()
        if re.fullmatch(r"[0-9a-f]{40}", branch):
            return branch
        hit = self._heads.get(url)
        if hit and _gone(hit[0]) < self.HEAD_CHECK_S or self._repo_resting(url):
            return hit[2] if hit else None
        api = f"https://api.github.com/repos/{owner}/{repo}/commits/{branch}"
        headers = {"Accept": "application/vnd.github.sha", **self.repo_headers(api)}
        if hit and hit[1]:
            headers["If-None-Match"] = hit[1]
        sha, etag = (hit[2], hit[1]) if hit else (None, None)
        try:
            with self._repo_client() as c:
                r = c.get(api, headers=headers, timeout=10)
                if r.status_code == 401 and "Authorization" in headers:
                    self._refused(headers)
                    headers.pop("Authorization")
                    r = c.get(api, headers=headers, timeout=10)
            if r.status_code == 200 and re.fullmatch(r"[0-9a-f]{40}", r.text.strip()):
                sha, etag = r.text.strip(), r.headers.get("etag")
            elif r.status_code != 304:
                sha = None  # rate limited or gone: read the branch as before until GitHub answers again
                if r.status_code >= 500:
                    self._repo_failed(url)
        except httpx.HTTPError:
            self._repo_failed(url)  # GitHub didn't answer: reading the repository's files would likely hang too
            sha = None
        with self._cache_lock:
            current = self._heads.get(url)
            if current is not hit:
                return current[2] if current else None
            if hit and sha and hit[2] and sha != hit[2]:
                self._index_epoch += 1
                self._index.pop(url, None)  # published something new: compare its index now, not in 5 minutes
                # Its quality.json and ratings.json too: else /quality shows the old tier for 10 minutes while the index
                # (and the apps reading it) already show the new one.
                for k in [k for k in list(self._small) if k.startswith(url.rstrip("/") + "/")]:  # list(): a snapshot, others add
                    self._small.pop(k, None)
            self._heads[url] = (time.time(), etag, sha)
        return sha

    def read_url(self, full: str) -> str:
        """Where to read one of a repository's files from: by its newest commit when the repository is published on
        GitHub (never a stale copy), else the address as it is."""
        for _, url in self.community_sources():
            base = url.rstrip("/") + "/"
            if full.startswith(base) and (sha := self.dist_commit(url.rstrip("/"))):
                m = self._RAW.match(url.rstrip("/"))
                return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{sha}/" + full[len(base):]
        return full

    INDEX_CACHE_S = 300  # GitHub's servers keep a published file 5 minutes; asking more often finds nothing new
    MAX_INDEX_BYTES = 64 << 20

    def index_paths(self, url: str) -> frozenset | None:
        """The titles a repository's index.json lists, or None when it can't be read (then every title is asked
        for on its own, as before). A library of thousands of titles would otherwise ask the repository about
        each one, nearly all of them answered "no notes": with the index, that is one request every ten minutes."""
        self.dist_commit(url.rstrip("/"))  # a new commit drops the kept index, so it's read again now
        with self._cache_lock:
            hit = self._index.get(url)
            epoch = self._index_epoch
        if hit and _gone(hit[0]) < (self.INDEX_CACHE_S if hit[1] is not None else self.MISSING_CACHE_S):
            return hit[1]
        if self._repo_resting(url):
            return hit[1] if hit else None  # not asked while it rests; not kept either, so asked again after
        paths, answered = None, False
        try:
            with self._repo_client() as c:
                full = f"{url.rstrip('/')}/index.json"
                with c.stream("GET", self.read_url(full), headers=self.repo_headers(full)) as r:
                    if r.status_code >= 500:
                        self._repo_failed(url)
                    answered = r.status_code in (200, 404, 410)
                    if r.status_code == 200:
                        body = bytearray()
                        for chunk in r.iter_bytes():
                            body += chunk
                            if len(body) > self.MAX_INDEX_BYTES:
                                raise ValueError("index too big")
                        data = read_json(body)
                        titles = data.get("titles") if isinstance(data, dict) else None
                        if isinstance(titles, list) and str(data.get("format", "")).startswith("factrack-index/0."):
                            paths = frozenset(t["path"] for t in titles
                                              if isinstance(t, dict) and isinstance(t.get("path"), str))
                            # A title whose entry changed (notes added, removed, ranked or graded), or that is new:
                            # read its notes again now instead of when its kept copy runs out.
                            prints = {t["path"]: json.dumps(t, sort_keys=True, default=str) for t in titles
                                      if isinstance(t, dict) and isinstance(t.get("path"), str)}
                            entries = {t["path"]: t for t in titles
                                       if isinstance(t, dict) and isinstance(t.get("path"), str)}
                            graded = {p: {k: v for k, v in t["quality"].items() if v in TIERS}
                                      for p, t in entries.items() if isinstance(t.get("quality"), dict)}
                            grades = graded or any(isinstance(t, dict) and "quality" in t for t in titles)
        except httpx.HTTPError:
            self._repo_failed(url)
            paths, answered = None, False
        except (ValueError, RecursionError):
            paths = None
        if not self._note_repo(url, paths, answered):
            paths = None
        with self._cache_lock:
            current = self._index.get(url)
            if epoch != self._index_epoch or current is not hit:
                return current[1] if current else None
            if paths is None:
                self._stale_indexes.add(url)
                if hit and hit[1] is not None:
                    paths = hit[1]  # prefer the previous listing when a repository goes offline
            else:
                self._stale_indexes.discard(url)
                before = self._index_prints.get(url)
                if before is not None:
                    for path in {p for p in prints if prints[p] != before.get(p)} | (set(before) - set(prints)):
                        self._supersede(path, url)
                        self._community.pop((url, path), None)
                self._index_prints[url] = prints
                self._index_entries[url] = entries
                if grades:
                    self._index_quality[url] = graded
                else:
                    self._index_quality.pop(url, None)
            self._index[url] = (time.time(), paths)
            return paths

    def nothing_there(self, url: str) -> str:
        """What a repository without an index is, in words: gone, or never filled."""
        return ("nothing there any more. Its facts stay in your library, and if it's gone for good you can take it out"
                if hashlib.sha256(url.encode()).hexdigest()[:32] in self._repos_known else "nothing published there yet")

    EMPTIED = 20, 10  # a collection of at least so many titles that lists less than one in so many of them now

    def _note_repo(self, url: str, paths: frozenset | None, answered: bool) -> bool:
        """Remember which repositories have had an index, to tell one that never held anything from one that is gone
        (renamed, made private, a sign-in page in front of it now) or was published nearly empty by mistake: its facts
        must not go from every library with it. False when what it lists now can't be all it has."""
        mark = hashlib.sha256(url.encode()).hexdigest()[:32]
        before = self._repos_known.get(mark)
        there = paths is not None and not (before and before >= self.EMPTIED[0] and len(paths) * self.EMPTIED[1] < before)
        if there:
            self._repos_gone.pop(url, None)
            if before != len(paths):
                self._repos_known[mark] = len(paths)
                try:
                    self.store._write_json(self.store.root / REPOS_KNOWN, self._repos_known)
                except OSError as e:
                    log.warning("Couldn't note a fact collection: %s", e)
        elif answered and url not in self._repos_gone and (before is not None or self._token_refused):
            self._repos_gone[url] = 0
            log.warning("The facts that were at %s aren't there any more. Those in your library stay. If they're gone for "
                        "good, take that collection out of Settings", shown(url))
        return there

    # ---- Quality tiers (SPEC 3.8) ----
    MAX_SMALL_BYTES = 1 << 20

    def _small_json(self, full: str, repo: str):
        """A small JSON file from a repository (quality.json, ratings.json), cached like bundles; None if absent."""
        hit = self._small.get(full)
        if hit and _gone(hit[0]) < (self.COMMUNITY_CACHE_S if hit[1] is not None else self.MISSING_CACHE_S):
            return hit[1]
        got = None
        try:
            with self._repo_client() as c:
                with c.stream("GET", self.read_url(full), headers=self.repo_headers(full)) as r:
                    if r.status_code >= 500:
                        self._repo_failed(repo)
                    if r.status_code == 200:
                        body = bytearray()
                        for chunk in r.iter_bytes():
                            body += chunk
                            if len(body) > self.MAX_SMALL_BYTES:
                                raise ValueError("too big")
                        got = read_json(body)
        except (httpx.HTTPError, ValueError, RecursionError):
            return hit[1] if hit else None  # couldn't read it now: keep what we had
        self._small[full] = (time.time(), got)
        return got

    def library_communities(self, keys: set[str]) -> dict:
        """Join the library to each enabled catalog once. Never open a video or fetch individual tracks."""
        sources, matches, seen = [], {}, set()
        lang = self.store.settings.notes_lang or "en"
        for label, url in self.community_sources():
            if url.rstrip("/") in seen:
                continue
            seen.add(url.rstrip("/"))
            # An unnamed custom community can have a private URL as its fallback name.
            name = label if label and label != url and "://" not in label else f"Community {len(sources) + 1}"
            try:
                paths = self.index_paths(url)
            except (httpx.InvalidURL, ValueError, TypeError):
                paths = None
            with self._cache_lock:
                entries = self._index_entries.get(url, {})
                stale = url in self._stale_indexes or self._repo_resting(url)
                current = self._index.get(url)
                if current and current[1] is not paths:
                    paths = current[1]
            source = len(sources)
            state = "unavailable" if paths is None else "cached" if stale else "current"
            sources.append({"name": name, "state": state})
            if paths is None:
                continue
            for key in keys.intersection(paths):
                entry = entries.get(key, {})
                count = entry.get("notes")
                if type(count) is int and count == 0:
                    continue
                match = {"source": source}
                if type(count) is int and 0 < count <= 2**53 - 1:
                    match["notes"] = count
                quality = entry.get("quality")
                if isinstance(quality, dict) and quality.get(lang) in TIERS:
                    match["tier"] = quality[lang]
                matches.setdefault(key, []).append(match)
        return {"sources": sources, "matches": matches}

    def index_quality(self, track_key: str) -> dict:
        """The default repository's tiers for a title, {lang: tier}, from its index (one cached request)."""
        sources = self.community_sources()
        if not sources:
            return {}
        url = sources[0][1]
        self.index_paths(url)
        return dict((self._index_quality.get(url) or {}).get(track_key) or {})

    def quality(self, track_key: str) -> list[dict]:
        """Each repository's tiers for a title (SPEC 10, /quality): [{"name", "url", "quality": {lang: {"tier",
        "next"}}}], the default first. A repository's own tiers are passed on as published; only a repository that
        grades nothing is graded here, from its bundle and votes. This server's own notes never get a tier."""
        if not re.match(r"^(movies|tv)/", track_key):
            return []
        out = []
        for name, url in self.community_sources():
            paths = self.index_paths(url)
            if paths is not None and track_key not in paths:
                continue
            base = url.rstrip("/")
            if url in self._index_quality:
                q = self._small_json(f"{base}/{track_key}/quality.json", url)
                if not isinstance(q, dict):  # published in the index, but its details couldn't be read
                    q = {lang: {"tier": t, "next": []} for lang, t in (self._index_quality[url].get(track_key) or {}).items()}
                q = {k: v for k, v in q.items() if isinstance(v, dict) and (v.get("tier") in TIERS or v.get("tier") is None)}
            else:
                bundle = self._community_one(track_key, url)
                if not bundle:
                    continue
                ratings = self._small_json(f"{base}/{track_key}/ratings.json", url)
                q = {lang: quality(bundle, lang, ratings if isinstance(ratings, dict) else None)
                     for lang in languages(bundle)}
            if q:
                out.append({"name": name, "url": shown(url), "quality": q})  # (public: without a password)
        return out

    COMMUNITY_CACHE_S = 600  # new facts should arrive soon; a title is fitted again only when its notes changed
    MAX_BUNDLE_BYTES = 16 << 20  # the biggest real bundle is well under 1 MB
    MISSING_CACHE_S = 300

    @contextmanager
    def _reading(self, track: str, url: str | None = None):
        """Only outstanding downloads and merges need a marker. Never lock during I/O or fitting."""
        token = object()
        with self._cache_lock:
            self._reads[token] = (track, url, threading.get_ident())
        try:
            yield token
        finally:
            with self._cache_lock:
                self._reads.pop(token, None)

    def _supersede(self, track: str, url: str | None = None) -> None:
        """Under the cache lock, retire older work for this title. Keep the caller's own
        merge when its download (or the index read inside it) supplies the new data."""
        for token, (key, repo, owner) in list(self._reads.items()):
            if key == track and (url is None or repo in (None, url)) and owner != threading.get_ident():
                del self._reads[token]

    def forget_community(self, track_key: str | None) -> None:
        """Get notes refreshes one title. Changing repositories resets every title."""
        with self._cache_lock:
            if track_key is None:
                self._forgotten += 1
                self._reads.clear()
                self._community.clear()
                self._bundles.clear()
            else:
                self._supersede(track_key)
                for k in [k for k in self._community if k[1] == track_key]:
                    del self._community[k]
                for source in ("community", "both"):
                    self._bundles.pop((track_key, source), None)
            self._index_epoch += 1
            self._index.clear()
            self._repo_down_until.clear()
            for k in [k for k in list(self._odd) if track_key in (None, k[1])]:
                self._odd.pop(k, None)

    def _read_whole(self, track_key: str, since: int) -> bool:
        """Were a title's files written from one whole answer of the community? Not when the collections were changed in
        Settings meanwhile (`since`: _forgotten before the first read) and one didn't answer after that: a title with two
        copies had all its facts beside one and a few beside the other, and counted as up to date, for good."""
        return self.store.settings.notes_source == "server" or self._forgotten == since or self.community_answered(track_key)

    def community_answered(self, track_key: str) -> bool:
        """Did every switched-on repository answer for this title (now, or earlier while this server has been
        running)? When one hasn't, "no community notes" only means it couldn't be reached: nothing should be
        rewritten on the strength of it."""
        self.community_bundles(track_key)
        return all((url, track_key) in self._community for _, url in self.community_sources())

    def _community_one(self, track_key: str, url: str) -> dict | None:
        hit = self._community.get((url, track_key))
        # "No notes for this title" is kept only a few minutes: newly published notes take a while to reach
        # GitHub's servers, and a title shouldn't stay without them for an hour because it was checked too early.
        if hit and _gone(hit[0]) < (self.COMMUNITY_CACHE_S if hit[1] is not None else self.MISSING_CACHE_S):
            return _unpack(hit[1])
        with self._reading(track_key, url) as token:
            try:
                bundle = self.fetch_community(track_key, url)
            except CommunityDown as e:
                # An outage is not evidence of missing notes. Prefer a concurrent refresh to the old copy.
                # (said once per outage: in a long job every title after the first said it again, thousands of lines)
                log.log(logging.DEBUG if "a moment ago" in str(e) or "no longer has" in str(e) else logging.WARNING,
                        "Couldn't read community notes: %s", e)
                if not isinstance(e, CommunityOdd):
                    self.community_down = time.time()
                current = self._community.get((url, track_key))
                return _unpack(current[1]) if current else None
            version = hashlib.sha256(json.dumps(bundle, sort_keys=True, default=str).encode()).hexdigest() if bundle else ""
            packed = _pack(bundle)
            with self._cache_lock:
                current = self._community.get((url, track_key))
                if token in self._reads and (current is hit or current is None):
                    if self._community_version(url, track_key) != version:
                        self._supersede(track_key, url)
                    self._community[(url, track_key)] = (time.time(), packed, version)
                    self._trim(self._community, 1)
                    return bundle
            return _unpack(current[1]) if current else None

    OTHER_TITLES_KEPT = 2000  # answers kept for titles that aren't in the library (apps may ask about any title)

    def _trim(self, kept: dict, at: int) -> None:
        """Under the cache lock: forget the oldest answers for titles that aren't in the library once there are
        more than OTHER_TITLES_KEPT of them. Anyone may ask about any title id, and each answer (nearly always
        "no facts") was kept for as long as the server ran. `at`: where the title is in the dict's keys."""
        library = self.title_groups()
        if len(kept) <= len(library) * max(1, len(self.community_sources())) * 3 + self.OTHER_TITLES_KEPT:
            return
        others = sorted((v[1] if kept is self._bundles else v[0], k) for k, v in kept.items() if k[at] not in library)
        for _, k in others[:max(0, len(others) - self.OTHER_TITLES_KEPT // 2)]:
            del kept[k]

    def _community_version(self, url: str, track_key: str):
        """What a title's community notes are, for knowing when a bundle needs building again."""
        hit = self._community.get((url, track_key))
        if not hit:
            return 0
        return hit[2] if len(hit) > 2 else hit[0]

    def community_bundles(self, track_key: str) -> list[dict]:
        """Every switched-on note repository's bundle for this title, the default first. Fetched at most once an
        hour per repository and title."""
        if not re.match(r"^(movies|tv)/", track_key):
            return []
        return [b for b in (self._community_one(track_key, url) for _, url in self.community_sources()) if b]

    def community_bundle(self, track_key: str, cues=None) -> dict | None:
        """Every note repository's notes for a title, merged (see merge_all)."""
        bundles = self.community_bundles(track_key)
        return self.merge_all(track_key, bundles, cues)

    FIT_CACHE_ENTRIES = 8
    FIT_CACHE_BYTES = 1 << 20  # per result, never retain the input subtitles

    def merge_all(self, track_key: str, bundles: list[dict], cues=None, own: dict | None = None) -> dict | None:
        """Bundles in priority order, merged into one: each adds the notes the ones before it don't have, and the
        rankings follow one another. `own` (this server's saved notes, already timed on this copy) comes first and
        is kept exactly. Bundles timed on a different copy are fitted to this copy using its dialogue; without that
        dialogue, only bundles timed like the first one add notes, because the others' times would be wrong."""
        bundles = [b for b in bundles if b]
        runtime = lambda b: (b.get("reference") or {}).get("runtime_ms")  # noqa: E731
        if own is None and len(bundles) <= 1:
            return bundles[0] if bundles else None
        base = own if own is not None else bundles[0]
        if all(runtime(b) == runtime(base) for b in bundles):
            dialogue = []
        else:
            dialogue = _cue_dicts(cues if cues is not None else self.dialogue_for(track_key))
        if own is None and dialogue:
            # No notes of our own: start from an empty bundle timed on this copy and fit every repository onto it.
            # Its editions map from the first repository's copy, which these times are no longer on.
            base = {k: v for k, v in bundles[0].items() if k not in ("notes", "official", "rejected", "editions")}
            base.update(notes=[], official=[], reference=dict(bundles[0].get("reference") or {},
                                                              runtime_ms=max(c["end_ms"] for c in dialogue)))
        else:
            bundles = bundles if own is not None else bundles[1:]
        # Item requests cannot use a title-only result. Reuse the expensive fit only for
        # identical merge inputs, including the full dialogue and all anchor data. Hidden
        # notes and viewer preferences are still applied after this step on each request.
        key = None
        if dialogue and bundles:
            h = hashlib.sha256()
            for part in (track_key, own is not None, base, bundles, dialogue):
                h.update(json.dumps(part, separators=(",", ":")).encode())
            key = h.digest()
            with self._fit_lock:
                cached = self._fits.get(key)
                if cached is not None:
                    self._fits.move_to_end(key)
            if cached is not None:
                return json.loads(cached)

        merged = base
        for b in bundles:
            merged = merge_bundles(merged, b, dialogue)
        result = merged if merged.get("notes") or own is not None else (bundles[0] if bundles else merged)
        if key is not None:
            payload = json.dumps(result, separators=(",", ":")).encode()
            if len(payload) <= self.FIT_CACHE_BYTES:
                with self._fit_lock:
                    self._fits[key] = payload
                    self._fits.move_to_end(key)
                    if len(self._fits) > self.FIT_CACHE_ENTRIES:
                        self._fits.popitem(last=False)
        return result

    def dialogue(self, video: Path, rating_key: str | None = None, progress=None) -> tuple[list, str]:
        """The dialogue of a video, and where it came from. For the first file of a film split into parts (pt1, pt2)
        it is the whole film's: every part's dialogue end to end, on the film's clock, so notes are written and fitted
        for the whole film and not only its first part. Raises NoSubtitles when there is none."""
        parts = self.parts_of(video, rating_key)
        if len(parts) < 2:
            return self.file_dialogue(video, rating_key, progress)
        own, where = [], None
        for part in parts:
            try:
                cues, found = self.file_dialogue(part, rating_key, progress)
            except NoSubtitles:
                cues, found = [], None
            own.append(cues)
            where = where or found
        lengths = self.part_lengths(parts, rating_key, own)
        if lengths is None or not any(own):
            return self.file_dialogue(video, rating_key, progress)  # can't place the later parts: the first one's
        return join_parts(own, lengths), f"{where} (all {len(parts)} parts)"

    def parts_of(self, video: Path, rating_key: str | None) -> list[Path]:
        """The parts of the film this file starts (pt1, pt2...), in order, or [video] for a file that isn't the first
        part of one."""
        item = self.items.get(rating_key) if rating_key else None
        if item is None:
            return [video]
        for group in stacked(self.local_videos(item), self._known_parts(rating_key)):
            if group[0] == video:
                return group
        return [video]

    def _known_parts(self, rating_key: str | None) -> list[list[Path]]:
        """The parts the media app itself says a film is split into (Jellyfin and Emby: each split version's files),
        as local paths in order."""
        item = self.items.get(rating_key) if rating_key else None
        stacks = item.extra.get("parts") if item is not None else None
        out = []
        for stack in stacks if isinstance(stacks, list) else []:
            if isinstance(stack, list) and len(stack) > 1 and all(isinstance(f, str) for f in stack):
                out.append([Path(f) if item.source == "files" else map_path(f, self.store.settings.path_mappings)
                            for f in stack])
        return out

    def part_lengths(self, parts: list[Path], rating_key: str | None,
                     own: list[list] | None = None) -> list[int] | None:
        """Each part's running time in ms: measured from the file, else as the media app measured it, else (only to
        place the parts after it) up to the end of its last line of dialogue. None when a part before the last can't
        be measured at all, so the parts after it can't be placed. Without cues, require real lengths for every part."""
        item = self.items.get(rating_key) if rating_key else None
        app = (item.extra.get("lengths") if item else None) or {}
        by_local = {}
        if isinstance(app, dict) and item is not None:
            for f, ms in app.items():
                local = Path(f) if item.source == "files" else map_path(f, self.store.settings.path_mappings)
                by_local[local] = ms
        out = []
        for i, part in enumerate(parts):
            n = self._file_length(part)
            if not n or n < 0:
                n = by_local.get(part)
            if type(n) is not int or n <= 0:
                if own is None:
                    return None
                n = None
            if not n and i < len(parts) - 1 and own[i]:
                n = max(c.end_ms for c in own[i])
            if not n:
                if i < len(parts) - 1:
                    return None
                n = max((c.end_ms for c in own[i]), default=0) or 1  # the last part: nothing comes after it
            out.append(int(n))
        return out

    def _file_length(self, video: Path) -> int | None:
        try:
            st = video.stat()
        except OSError:
            return None
        key = (str(video), st.st_size, st.st_mtime_ns)
        if key not in self._lengths:
            self._lengths[key] = video_duration_ms(video)
        return self._lengths[key]

    def video_length(self, item: PlexItem) -> int | None:
        """How long a title's file runs (its first file, when it has several)."""
        video = self.local_video(item)
        return self._file_length(video) if video else None

    def file_dialogue(self, video: Path, rating_key: str | None = None, progress=None) -> tuple[list, str]:
        """The dialogue of one video file, and where it came from: a sidecar or embedded track first, then the
        subtitles the media app itself downloaded for that file. Raises NoSubtitles when there are none."""
        try:
            # never a file this server wrote, whatever it's called (a combined track coded "eng" is still ours)
            _, where, cues = find_dialogue(video, self.store.root / "cache", progress, skip=self._ours)
            return cues, where
        except NoSubtitles as first:
            item = self.items.get(rating_key) if rating_key else None
            if not rating_key or (item is not None and item.source == "files"):
                raise
            try:
                if item is not None and item.source in SERVER_KINDS:
                    return self.server_dialogue(video, item)
                return self.plex_dialogue(video, rating_key)
            except OtherTimes as other:
                raise first if isinstance(first, (OtherTimes, UnreadSubtitles)) else other
            except (NoSubtitles, httpx.HTTPError, OSError, ValueError, subprocess.SubprocessError):
                raise first

    def server_dialogue(self, video: Path, item: PlexItem) -> tuple[list, str]:
        """Subtitles Jellyfin or Emby keeps for the file (downloaded by its plugins), as text."""
        mappings = self.store.settings.path_mappings
        file = next((f for f in item.files if map_path(f, mappings) == video), None)
        if file is None:
            raise NoSubtitles("No matching video path for this edition")
        # A later part has its own item ID and downloads.
        part_id = (item.extra.get("part_ids") or {}).get(file)
        srv, against = self.media_server(item.source), None
        try:
            meta = srv.item(part_id or item.extra.get("id") or item.rating_key.split("-", 1)[-1])
            for st in srv.subtitle_streams(meta, file):
                try:
                    cues = self._download_dialogue(srv, item.rating_key, file, st)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in (404, 410):
                        raise
                    continue  # the index still lists a subtitle that was removed
                if cues:
                    try:
                        return self._on_its_clock(video, self._download_path(srv, item.rating_key, file, st), cues,
                                                  f"the subtitles {srv.name} downloaded ({st['title'] or st['lang']})")
                    except OtherTimes as e:
                        against = against or e
            raise against or NoSubtitles(f"{srv.name} has no English text subtitles for this file either")
        finally:
            srv.client.close()

    def plex_dialogue(self, video: Path, rating_key: str) -> tuple[list, str]:
        px = self.plex()
        meta = px.item(rating_key)
        mappings = self.store.settings.path_mappings
        plex_file = next((f for f in _files(meta) if map_path(f, mappings) == video), None)
        if plex_file is None:
            raise NoSubtitles("No matching Plex file for this edition")
        against = None
        for s in plex_subtitle_streams(meta, plex_file):
            cues = self._download_dialogue(px, rating_key, plex_file, s)
            if cues:
                try:
                    return self._on_its_clock(video, self._download_path(px, rating_key, plex_file, s), cues,
                                              f"the subtitles Plex downloaded ({s['title'] or s['lang']})")
                except OtherTimes as e:
                    against = against or e
        raise against or NoSubtitles("Plex has no English text subtitles for this file either")

    def _on_its_clock(self, video: Path, path: Path, cues: list, called: str) -> tuple[list, str]:
        """Subtitles the media app downloaded are as often from another release as a file next to the video, so the
        video's own subtitles check and move them the same way. Raises OtherTimes when those say they aren't for it."""
        moved, where, cues = match_to_video(path, cues, video, path.parent, copy_tag(video), called=called)
        if moved is None:
            raise OtherTimes(where)
        return cues, where

    def _download_path(self, client, item: str, file: str, stream: dict) -> Path:
        key = (str(client.url), self.store.state_key(item), file, stream["id"], stream["key"], stream["ext"])
        return self.store.root / "cache" / (hashlib.sha256(json.dumps(key).encode()).hexdigest() + ".srt")

    def _download_dialogue(self, client, item: str, file: str, stream: dict) -> list:
        """Only cache a complete, readable subtitle for the exact server, copy and stream."""
        cache = self.store.root / "cache"
        dest = self._download_path(client, item, file, stream)
        if dest.is_file():
            cues = read_srt(dest)
            if cues:
                return cues
        with making(cache) as (folder, keep):
            part = folder / "dialogue.srt"
            if stream["ext"] == "srt":
                part.write_bytes(client.download(stream["key"]))
            else:
                if not shutil.which("ffmpeg"):
                    return []
                raw = folder / ("raw." + stream["ext"])
                raw.write_bytes(client.download(stream["key"]))
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-f", "srt", str(part)],
                               check=True, timeout=300)
            cues = read_srt(part)
            if cues:
                keep(part, dest)
            return cues

    def title_groups(self) -> dict[str, list[PlexItem]]:
        """Group once per library snapshot. A fresh scan replaces items, a folder rematch edits it in place."""
        items, revision = self.items, self._match_revision
        cached = self._title_groups
        if cached is not None and cached[0] is items and cached[1] == len(items) and cached[2] == revision:
            return cached[3]
        snapshot = tuple(items.values())
        groups: dict[str, list[PlexItem]] = {}
        for item in snapshot:
            if key := item.track_key:
                groups.setdefault(key, []).append(item)
        if items is self.items and revision == self._match_revision:
            self._title_groups = (items, len(snapshot), revision, groups)
        return groups

    def titles_with(self, files: list[str]) -> list[tuple[str, PlexItem]]:
        """The titles that have one of these video files: the episodes of S01E01-E02, a film in two libraries. Kept
        like title_groups(): looking through the whole library for each title of a long job took most of the time
        of the thousands of titles that have no facts."""
        items, revision = self.items, self._match_revision
        kept = self._files_of
        if kept is None or kept[0] is not items or kept[1] != len(items) or kept[2] != revision:
            of: dict[str, list[tuple[str, PlexItem]]] = {}
            snapshot = tuple(items.items())
            for key, item in snapshot:
                for f in item.files:
                    of.setdefault(f, []).append((key, item))
            kept = self._files_of = (items, len(snapshot), revision, of)
        return list({k: (k, it) for f in files for k, it in kept[3].get(f, ())}.values())

    def dialogue_for(self, track_key: str) -> list:
        """Representative dialogue for title-only requests. Never use it for a known item or file."""
        for item in self.title_groups().get(track_key, ()):
            video = self.local_video(item)
            if video:
                try:
                    return self.dialogue(video, item.rating_key)[0]
                except NoSubtitles:
                    return []
        return []

    def item_dialogue(self, item: PlexItem, video: Path | None = None) -> list:
        """A missing subtitle is an explicit empty fit. Never fall back to another cut of this title."""
        video = video or self.local_video(item)
        if video:
            try:
                return self.dialogue(video, item.rating_key)[0]
            except NoSubtitles as e:
                self._why_none[item.rating_key] = type(e)(str(e))  # (not e, which keeps all it was reading)
        return []

    BUNDLE_CACHE_S = 600

    def bundle_for(self, track_key: str, source: str | None = None, cues=None, stale_ok: bool = False) -> dict | None:
        """See _bundle_for. Kept for a few minutes, until this title's notes, hidden notes, community notes or
        note settings change: fitting a title's notes to its dialogue takes most of a second, and pages ask often.

        stale_ok (the title list, which reads every title at once): a kept bundle whose title hasn't changed is
        handed out even when its few minutes are up, and built again in the background. Read it, never change it:
        it is the kept copy itself. Building every title on request took longer than apps wait."""
        if cues is not None:
            return self._bundle_for(track_key, source, cues)
        source = source or self.store.settings.notes_source
        if source != "server":
            self._recheck_indexes()
        try:
            path = self.store.track_path(track_key)
        except KeyError:
            return None
        key = self._bundle_key(track_key, source, path)
        hit = self._bundles.get((track_key, source))
        if hit and hit[0] == key and stale_ok:
            # The caller can use the previous version until the refresh finishes.
            if _gone(hit[1]) >= self.BUNDLE_CACHE_S:
                self._refresh_later(track_key, source)
            return hit[2].read()
        if hit and hit[0] == key and _gone(hit[1]) < self.BUNDLE_CACHE_S:
            return hit[2].read(private=True)
        with self._reading(track_key) as token:
            out = self._bundle_for(track_key, source)
            cached = _Kept(track_key, source, out)
            sources = self.community_sources()
            with self._cache_lock:
                # Never attach today's version to yesterday's result if a refresh won the race.
                if token in self._reads:
                    community = tuple((url, self._community_version(url, track_key)) for _, url in sources)
                    self._bundles[(track_key, source)] = (key[:4] + (community,), time.time(), cached)
                    self._trim(self._bundles, 0)
            return out

    def _recheck_indexes(self) -> None:
        """Read each repository's index again once its few minutes are up (else it's a cached lookup): a title whose
        entry changed has its kept notes dropped there, so a kept bundle isn't handed out for minutes after the
        community changed it. Only for repositories whose index this server already reads."""
        for _, url in self.community_sources():
            if url in self._index:
                self.index_paths(url)

    @staticmethod
    def _stamp(p: Path) -> int:
        return p.stat().st_mtime_ns if p.exists() else 0

    def _bundle_key(self, track_key: str, source: str, path: Path) -> tuple:
        community = tuple((url, self._community_version(url, track_key)) for _, url in self.community_sources())
        return (track_key, source, self._stamp(path), self._stamp(path.with_suffix(".layer")), community)

    def kept_bundle(self, track_key: str, source: str, *, summary: bool = False):
        """The kept bundle for a title if what it was built from hasn't changed, however old (built again in the
        background once its few minutes are up), else NOT_KEPT. With summary=True, no note data is decoded.
        Read it, never change it."""
        try:
            path = self.store.track_path(track_key)
        except KeyError:
            return NOT_KEPT
        if source != "server":
            self._recheck_indexes()
        hit = self._bundles.get((track_key, source))
        if not hit or hit[0] != self._bundle_key(track_key, source, path):
            return NOT_KEPT
        if _gone(hit[1]) >= self.BUNDLE_CACHE_S:
            self._refresh_later(track_key, source)
        return hit[2].row if summary else hit[2].read()

    def list_print(self, track_key: str, source: str) -> str | None:
        """What a title's row in the title list depends on, in a form that survives a restart: this server's own
        notes and hidden notes (by file time) and, unless only this server's notes count, each switched-on
        repository's index entry for the title. None when a repository's index can't be read: then a saved row
        can't be trusted."""
        try:
            path = self.store.track_path(track_key)
        except KeyError:
            return None
        parts = [str(self._stamp(path)), str(self._stamp(path.with_suffix(".layer")))]
        if source != "server":
            for _, url in self.community_sources():
                prints = self._index_prints.get(url)
                if prints is None:
                    return None
                parts += [url, prints.get(track_key, "")]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()

    @staticmethod
    def _missing_fields(state: dict, message: str) -> dict:
        """A confirmed miss supersedes the previous counts. The last export is a separate file on disk."""
        fields = dict(status="missing", progress=1, live=None)
        if state.get("sidecar"):
            message += " Existing subtitle files may still show earlier facts."
        if any(state.get(key) for key in ("sidecar", "notes", "available", "unchecked", "community_ids",
                                          "community_print", "origin", "sync")):
            fields.update(notes=0, available=0, unchecked=0, community_ids=[], community_print="", origin=None, sync={})
        return dict(fields, message=message)

    def _no_facts(self, key: str, item: PlexItem, message: str) -> dict:
        """The fields for a title that is known to have no facts to show (the community answered and has none, or
        was switched off, or Where facts come from is this server only, and nothing is saved here). The files
        written earlier go with them: a title that says it has no facts must not keep showing some in the player.
        They come back by themselves when facts do. A file somebody else wrote or changed is never touched, and a
        community that merely couldn't be reached never gets here."""
        state = self.store.get_state(key)
        fields = self._missing_fields(state, message)
        # (not only when the status knows of files: a folder moved with its files in it is a new title to us)
        if self._miss_confirmed(item) and self._withdraw_files(item):
            fields.update(sidecar=None, message=message)
        return fields

    def _miss_confirmed(self, item: PlexItem) -> bool:
        return bool(item.track_key) and (self.store.settings.notes_source == "server"
                                         or self.community_answered(item.track_key))

    def _withdraw_files(self, item: PlexItem) -> bool:
        """Remove our files beside a title that has no facts left. True when none of its fact files are left."""
        key = item.rating_key
        others = [k for k, it in self.titles_with(item.files) if k != key and it.track_key
                  and self.store.get_state(k).get("status") in ("ready", "empty")]
        if others:  # the other episode of a double episode: the file is its as well, and is written without these facts
            if self.store.get_state(key).get("sidecar"):
                for k in others:
                    self.enqueue(k, "community")
            return True
        if not (videos := self.local_videos(item)):
            return False  # renamed or moved this moment: its files are looked for once the library has been read
        try:
            removed = self.drop_sidecars(item)
            for video in videos:
                self._clear_renamed(video)
            left = self.own_sidecars(item)
        except OSError as e:
            log.warning("%s: couldn't remove its subtitle files: %s", item.label, disk_trouble(e) or e)
            return False
        if left:
            return False
        if removed:
            log.info("%s: no facts left to show, removed %d subtitle file%s", item.label, removed,
                     "" if removed == 1 else "s")
            self.refresh_in_app(item)
        # a file under our name that isn't ours (edited by hand) stays, and the status goes on saying so
        return not any(f.exists() for f in self._their_files(item))

    def _their_files(self, item: PlexItem) -> list[Path]:
        return [video.with_name(f"{video.stem}.{code}.srt") for video in self.local_videos(item)
                for code in dict.fromkeys(self._track_codes(item, video))]

    def _own_facts_only(self) -> bool:
        """The community's facts aren't shown: Where facts come from is this server only, or every collection is off."""
        return self.store.settings.notes_source == "server" or not self.community_sources()

    def _says_nothing_yet(self) -> str:
        """Why a title shows no facts when there is no AI to write some, and what helps."""
        if self.store.settings.notes_source == "community":  # (first ones added here wouldn't be shown)
            return "Nobody has added this title to the community yet. Factrack shows its facts once somebody does."
        return NOTHING_YET if not self._own_facts_only() else (NOTHING_HERE + " You can add the first ones yourself, "
                                                               "or set up an AI in Settings to write them.")

    def _own_not_shown(self, track_key: str | None) -> str:
        """With "Community only": this server has facts for the title that no player shows. "No facts to show yet" sent
        people looking for what went wrong."""
        if self.store.settings.notes_source != "community" or not track_key:
            return ""
        return OWN_NOT_SHOWN if (self.store.load_track(track_key) or {}).get("notes") else ""

    def _covered_elsewhere(self, item: PlexItem, trigger: str) -> bool:
        """With "This server only": the community has facts for the title, so the AI doesn't write (and cost
        something) by itself. It does when someone asks for this title."""
        return (self.store.settings.notes_source == "server" and trigger != "manual"
                and self.store.load_track(item.track_key) is None and self.may_have_community_notes(item.track_key))

    def _nothing_known(self, track_key: str | None) -> bool:
        """Every switched-on repository's current index was read and none lists this title, and nothing is saved for
        it here. False whenever that isn't certain (an outage, a repository without an index). What isn't shown
        doesn't count: with "This server only", every check read the subtitles of every video without facts again, for
        nothing, and with "Community only" those of every title with facts of this server's own."""
        if not track_key:
            return False
        if self._own_facts_only():
            return self.store.load_track(track_key) is None
        theirs = self.store.settings.notes_source == "community"  # (then what is saved here isn't shown)
        for _, url in self.community_sources():
            paths = self.index_paths(url)
            cached = self._community.get((url, track_key))
            if (paths is None or track_key in paths or self._repo_resting(url) or url in self._stale_indexes
                    or (cached and cached[1] is not None)):
                return False
        try:
            return theirs or not self.store.track_path(track_key).exists()  # (facts hidden here are the community's own)
        except (KeyError, OSError):
            return False

    def scheduled_index_miss(self, item: PlexItem) -> bool:
        """Finish an unlisted title without opening videos when writing requires a button press or playback.
        A missing index, a saved track or a previous failure still needs the normal worker."""
        s = self.store.settings
        track = item.track_key
        sources = self.community_sources()
        # (no AI is the free setup, whatever "When the AI writes facts" still says: its default is every new title)
        waiting = lambda: s.ai_provider == "none" or s.ai_when in ("ask", "play") or s.notes_source == "community"  # noqa: E731
        waits = waiting()
        if not track or not (waits or self._covered_elsewhere(item, "nightly")) or not self._nothing_known(track):
            return False
        # Index reads can block. Never hold the media lock for them, or undo a request or switch made meanwhile.
        key = item.rating_key
        with self._media_lock:
            state = dict(self.store.get_state(key))  # (as it is now, also after the change below)
            if (self.items.get(key) is not item or key in self._triggers or self.current == key
                    or state.get("status", "new") not in ("new", "missing")):
                return True
            if (track != item.track_key or waits != waiting()
                    or sources != self.community_sources()):
                return False
            message = self._why_no_facts(item, "nightly")
            if not message:
                return False
            message += " Subtitles will be checked when facts are available or requested."
            fields = self._missing_fields(state, message)
            if any(state.get(k) != v for k, v in fields.items()):
                self.store.set_state(key, trigger="nightly", **fields)
        left = state.get("sidecar") or state.get("status", "new") == "new" and any(
            any(self._receipt(p := v.with_name(f"{v.stem}.{code}.srt")).is_file() or self._owned(p)
                for code in self._all_codes(v)) or self._renamed_beside(v) for v in self._mapped(item))
        if left and self._miss_confirmed(item) and self._withdraw_files(item):
            # files left by a version that kept them after a withdrawal (0.4.21 to 0.6.0), or written for this video
            # when another media server listed it
            self.store.set_state(key, sidecar=None, message=message)
        return True

    def may_have_community_notes(self, track_key: str) -> bool:
        """Could a switched-on repository have notes for this title: one lists it, or one's index can't be read."""
        return any(paths is None or track_key in paths
                   for paths in (self.index_paths(url) for _, url in self.community_sources()))

    def index_entry(self, track_key: str) -> dict | None:
        """The one switched-on repository index entry for a title, when exactly one repository lists it and this
        server has nothing of its own for it (no notes, no hidden notes): its counts are then what the title's
        bundle holds (SPEC 3.6). None otherwise."""
        try:
            path = self.store.track_path(track_key)
        except KeyError:
            return None
        if path.exists() or path.with_suffix(".layer").exists():
            return None
        found = [self._index_entries.get(url, {}).get(track_key) for _, url in self.community_sources()]
        found = [e for e in found if e]
        return found[0] if len(found) == 1 else None

    def _refresh_later(self, track_key: str, source: str) -> None:
        with self._refresh_lock:
            self._refresh_wanted.add((track_key, source))
            if self._refresh_busy:
                return
            self._refresh_busy = True
        threading.Thread(target=self._refresh_worker, daemon=True, name="bundle-refresh").start()

    def _refresh_worker(self) -> None:
        """Build again, one at a time, the bundles handed out past their time."""
        while True:
            with self._refresh_lock:
                if not self._refresh_wanted:
                    self._refresh_busy = False
                    return
                track_key, source = self._refresh_wanted.pop()
            try:
                self.bundle_for(track_key, source)  # past its time, so built afresh (the community re-read if due)
            except Exception:  # one title's trouble mustn't stop the others
                log.exception("Couldn't build %s again", track_key)

    def _bundle_for(self, track_key: str, source: str | None = None, cues=None) -> dict | None:
        """The notes to use for a title, timed on this copy where its dialogue is known.

        Two layers: the community's notes, always read fresh from the repositories (never copied here), and this
        server's own layer: notes written here (by a person, the AI or an import), edits to community notes (saved
        under the community note's id) and community notes hidden here. server: the own layer only. community:
        the repositories only. both: the community's notes first, then this server's, without repeats."""
        source = source or self.store.settings.notes_source
        own, bundles = self._layers(track_key, source)
        return self._merge_layers(track_key, source, own, bundles, cues)

    def _layers(self, track_key: str, source: str) -> tuple[dict | None, list[dict]]:
        if source not in SOURCES:
            raise ValueError(f"source must be one of {', '.join(SOURCES)}")
        own = self.store.load_track(track_key) if source != "community" else None
        bundles = self.community_bundles(track_key) if source != "server" else []
        return own, bundles

    def bundle_for_item(self, item: PlexItem, source: str | None = None, *, cues=None,
                        video: Path | None = None) -> tuple[dict | None, list]:
        """Fit from the original layers. A title-wide merge may already have dropped this cut's scenes.
        Check for notes before opening the file and reuse the same dialogue for the player's final sync."""
        if not item.track_key:
            return None, []
        source = source or self.store.settings.notes_source
        if source != "server" and cues is None:
            self._recheck_indexes()
        own, bundles = self._layers(item.track_key, source)
        if own is None and not bundles:
            return None, []
        if cues is None:
            cues = self.item_dialogue(item, video)
        return self._merge_layers(item.track_key, source, own, bundles, cues), cues

    def _merge_layers(self, track_key: str, source: str, own: dict | None, bundles: list[dict],
                      cues) -> dict | None:
        if not bundles:
            return own
        hidden = set(self.store.load_layer(track_key).get("hidden", []))
        fresh = False
        if own is None and source == "both":  # nothing of our own: fit the community's onto this copy if we can
            dialogue = cues if cues is not None else self.dialogue_for(track_key)
            if dialogue:
                end = max(c.end_ms if hasattr(c, "end_ms") else c["end_ms"] for c in dialogue)
                own = {k: v for k, v in bundles[0].items() if k not in ("notes", "official", "rejected", "generated")}
                own.update(notes=[], official=[], reference=dict(bundles[0].get("reference") or {}, runtime_ms=end))
                cues = dialogue
                fresh = True
        if own is not None and source == "both":
            own = checked_wins(own, bundles)
            if cues is not None and not _cue_dicts(cues):
                own = on_their_clock(own, bundles[0])
        merged = self.merge_all(track_key, bundles, cues, own=own)
        if fresh and merged.get("editions"):
            # The maps to other cuts start from the first repository's clock. Notes the dialogue moved are no longer
            # on it; when it moved none, they still are, and the copy's cut can place them (fit_for_video).
            was = {n["id"]: n["start_ms"] for n in bundles[0].get("notes") or [] if fk_usable(n)}
            now = {n["id"]: n["start_ms"] for n in merged.get("notes") or [] if fk_usable(n)}
            if now == was:
                merged = dict(merged, reference=bundles[0].get("reference") or {})
            else:
                merged = {k: v for k, v in merged.items() if k != "editions"}
        if merged and hidden and source == "both":
            keep = [n for n in merged.get("notes") or [] if n.get("id") not in hidden]
            merged = dict(merged, notes=keep, official=[i for i in merged.get("official") or []
                                                        if i in {n.get("id") for n in keep}])
        return community_first(merged, bundles) if own is not None else merged

    def prepare_edits(self, track_key: str, posted: dict, cues=None) -> tuple[dict | None, dict]:
        """Prepare both layers before the revision check. Only notes written here, and community
        notes they changed, go into this server's layer; community notes they deleted are hidden here. Notes of
        ours the view leaves out (because the community now has the same fact, usually after we shared it) stay."""
        shown = self.bundle_for(track_key, "both", cues) or {}
        theirs = {n["id"]: n for b in self.community_bundles(track_key) for n in b.get("notes") or []
                  if isinstance(n, dict) and "id" in n}
        was = {n["id"]: n for n in shown.get("notes") or []}
        own = self.store.load_track(track_key)
        own_notes = {n["id"]: n for n in (own or {}).get("notes") or []}
        keep = []
        for n in posted.get("notes") or []:
            if n.get("id") in theirs and n.get("id") not in own_notes and _same_note(n, was.get(n["id"])):
                continue  # a community note left as it was: it keeps following the community
            keep.append(n)
        posted_ids = {n.get("id") for n in posted.get("notes") or []}
        keep += [n for i, n in own_notes.items() if i not in was and i not in posted_ids]  # out of view, not deleted
        layer = self.store.load_layer(track_key)
        layer["hidden"] = sorted((set(layer.get("hidden", [])) | {i for i in was if i in theirs and i not in posted_ids})
                                 - posted_ids)
        ids = {n["id"] for n in keep}
        order = [i for i in posted.get("official") or [] if i in ids]
        order += [i for i in (own or {}).get("official") or [] if i in ids and i not in order]
        order += sorted(ids - set(order))
        base = own or {k: v for k, v in posted.items() if k not in ("notes", "official", "rejected")}
        track = dict(base, notes=sorted(keep, key=lambda n: n["start_ms"]), official=order)
        # Putting a rejection back creates a new note, possibly with corrected text.
        # Accept only removals from our original list, never replacements or extra entries.
        old, remaining = base.get("rejected"), posted.get("rejected")
        if isinstance(old, list) and isinstance(remaining, list) and 0 < len(old) - len(remaining) <= len(posted_ids - was.keys()):
            originals = iter(old)
            if all(entry in originals for entry in remaining):
                track["rejected"] = remaining
        if posted.get("reference"):
            track["reference"] = posted["reference"]
        if not keep and not (own or {}).get("generated"):
            return None, layer  # nothing of our own left: just the community's notes
        return track, layer

    def drop_old_copies(self, track_key: str) -> dict | None:
        """Remove notes saved here that are unchanged copies of the community's, so they follow the community
        again. Returns what's left of this server's own layer (None when nothing is)."""
        own = self.store.load_track(track_key)
        theirs = {n["id"]: n for b in self.community_bundles(track_key) for n in b.get("notes") or []
                  if isinstance(n, dict) and "id" in n}
        if own is None or not theirs:
            return own
        keep = [n for n in own.get("notes") or [] if not (n.get("id") in theirs and _same_note(n, theirs[n["id"]], timing=True))]
        if len(keep) == len(own.get("notes") or []):
            return own
        ids = {n["id"] for n in keep}
        updated = dict(own, notes=keep, official=[i for i in own.get("official") or [] if i in ids]) if keep else None
        if not self.store.replace_if_current(track_key, own, updated):
            return self.store.load_track(track_key)
        return updated

    def to_share(self, track_key: str, cues=None, include_trivia: bool = False) -> list[dict]:
        """This server's own notes the community doesn't have yet: written here, not a community note's id, and
        not the same fact as a community note (which is what a note becomes once its share is merged)."""
        own = self.store.load_track(track_key)
        if own is None:
            return []
        shown = {n["id"]: n for n in (self.bundle_for(track_key, "both", cues) or {}).get("notes") or []}
        community = [n for b in self.community_bundles(track_key) for n in b.get("notes") or [] if isinstance(n, dict)]
        theirs = {n.get("id") for n in community}
        # Shared already (the community has the same fact, maybe still waiting for review): not offered again.
        # A note whose only proof is a trivia site can't be shared: the community doesn't accept that as proof.
        # A trivia-site source next to a good one is left out of what's shared: the community refuses any note that
        # cites one, since its proof quote would republish that site's text.
        from .importer import only_trivia_sites, trivia_site

        def shareable(n: dict) -> dict:
            if include_trivia:
                return n
            return dict(n, sources=[s for s in n.get("sources") or []
                                    if not (isinstance(s, dict) and trivia_site(s.get("url")))])
        return [shareable(shown[n["id"]]) for n in own.get("notes") or [] if n["id"] in shown and n["id"] not in theirs
                and not any(same_note_fact(n, c) for c in community) and (include_trivia or not only_trivia_sites(n.get("sources")))]

    def community_ids(self, track_key: str) -> list[str]:
        """Every note id the switched-on repositories have for a title: tells when new community notes arrive."""
        return sorted({n["id"] for b in self.community_bundles(track_key) for n in b.get("notes") or []
                       if isinstance(n, dict) and isinstance(n.get("id"), str)})

    def community_print(self, track_key: str) -> str:
        """A fingerprint of everything the switched-on repositories say that decides what a title shows. Ids alone miss
        the changes that matter most once a note is in: a person checking it (reviewed), a corrected fact, a retimed
        moment. The ranking counts too: with Light or Medium, votes decide which facts show, and a server went on showing
        the old choice for good. A different print means the subtitles in Plex and the Library's counts are out of date."""
        said = []
        for b in self.community_bundles(track_key):
            notes = sorted((n for n in b.get("notes") or [] if isinstance(n, dict)), key=lambda n: str(n.get("id")))
            if notes:
                said.append([notes, *(b.get(k) for k in ("official", "reference", "editions"))])
        if not said:
            return ""
        return hashlib.sha256(json.dumps(said, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]

    def check_community(self, rating_key: str) -> dict:
        """Look at the community's notes for one title afresh and send them to Plex. Never asks the AI."""
        item = self.items[rating_key]
        if not item.track_key:  # (it lost its match while it waited)
            return self.process(rating_key, trigger="community")
        self.forget_community(item.track_key)
        if not self.community_answered(item.track_key):
            # Not "its notes were removed": leave the subtitles as they are (rewriting them now would drop every
            # community note from them), and say so.
            st = self.store.get_state(rating_key)  # "queued" by now: go back to what the title showed before
            was = "ready" if st.get("notes") else "empty" if st.get("sidecar") else "missing"
            previous = st.get("before") if st.get("status") in ("queued", "working") else st.get("status")
            if previous in ("ready", "empty", "missing", "no-subs", "error"):
                was = previous
            return self.store.set_state(rating_key, status=was, progress=1, unanswered=True, message="Couldn't reach "
                                        "the community facts just now, so nothing was changed. Factrack tries again by "
                                        "itself.")
        if self.store.load_track(item.track_key) is None:
            return self.process(rating_key, trigger="community")
        before = set(self.store.get_state(rating_key).get("community_ids") or [])
        st = self.send(rating_key)
        new = len(set(st.get("community_ids") or []) - before)
        if st.get("status") in ("ready", "empty"):
            st = self.store.set_state(rating_key, message=(
                f"Checked the community: {new} new fact{'' if new == 1 else 's'}. " if new
                else "Checked the community: nothing new. ") + st.get("message", ""))
        return st

    # ---- The pipeline for one title ----
    def ai_permission(self, trigger: str) -> str | None:
        """None if the AI may write notes now for this trigger, else why not (shown on the title)."""
        s = self.store.settings
        if trigger == "manual":
            return None  # you pressed the button for this title
        own = self._own_facts_only()
        none = NOTHING_HERE if own else "No community facts yet."
        if s.notes_source == "community" and s.ai_provider != "none" and not trigger.startswith("app"):
            # What it writes is this server's own: it cost something for every title, and no player ever showed it.
            # (An app that asks for some can show this server's own whatever players here show.)
            return none + " The AI writes none by itself while Where facts come from, in Settings, is Community only."
        if trigger == "community":
            if s.ai_provider == "none":
                return self._says_nothing_yet()
            return ((none if own else "The community has no facts for this title yet.")
                    + " Press Get facts to have the AI write some.")
        if trigger in ("new", "nightly") and s.ai_when != "new":
            return none + (" The AI writes some the first time someone plays it." if s.ai_when == "play"
                           else " Press Get facts to have the AI write some.")
        if trigger == "play" and s.ai_when == "ask":
            return f"{none} Press Get facts to have the AI write some."
        if trigger == "fill" and s.ai_when == "ask":
            return "Maximalist fills empty stretches on its own only when the AI may write facts by itself. Press Fill the gaps."
        if trigger in ("app", "app-fill", "app-more") and not s.app_generate:
            return ("This server doesn't let apps ask the AI for facts. Turn on \"Let apps ask for facts\" in the "
                    "server's Settings.")
        u = self.store.usage()
        if s.ai_daily_limit and u["auto_today"] >= s.ai_daily_limit:
            return f"Waiting: the AI has written {s.ai_daily_limit} titles today, your daily limit. More tomorrow."
        if s.ai_monthly_limit and u["auto_month"] >= s.ai_monthly_limit:
            return f"Waiting: the AI has written {s.ai_monthly_limit} titles this month, your monthly limit."
        return None

    def _why_no_facts(self, item: PlexItem, trigger: str, again: bool = False) -> str | None:
        """What a title without facts says; None when the AI may write some now (`again`: in place of those it has)."""
        if not again and (kept := self._own_not_shown(item.track_key)):
            return kept
        if self.store.settings.ai_provider == "none":
            return self._says_nothing_yet()
        if self._covered_elsewhere(item, trigger):
            return f"{NOTHING_HERE} Press Get facts to have the AI write some."
        return self.ai_permission(trigger)

    def _newer_notes(self, rating_key: str) -> dict:
        """Keep a newer save and any publish result it already produced."""
        current = self.store.get_state(rating_key)
        status = current.get("status")
        if status in (None, "queued", "working"):
            status = "review"
        return self.store.set_state(rating_key, status=status, progress=1, live=None, finished=time.time(),
                                    message="Facts changed while this was running. Kept the newer version.")

    def process(self, rating_key: str, force_generate: bool = False, trigger: str = "manual") -> dict:
        item = self.items.get(rating_key)
        if item is None:
            raise KeyError(rating_key)
        was = self.store.get_state(rating_key)
        was = was.get("before") if was.get("status") in ("queued", "working") else was.get("status")

        # A long job looks at every title, and most have nothing: two lines each for thousands of them pushed everything
        # else out of the log (and onto the disk). They're counted, and said in one line at the end.
        started = trigger not in RESUMED
        starting = "%s: starting (asked by %s; files: %s)", item.label, trigger, ", ".join(item.files) or "none"
        if started:
            log.info(*starting)

        def st(key, **fields):
            nonlocal started
            if not started and fields.get("status") == "missing":
                self._nothing_yet += 1
            elif "status" in fields or "message" in fields:
                if not started:
                    started = True
                    log.info(*starting)
                lvl = logging.WARNING if fields.get("status") in ("error", "no-subs", "no-sources", "skipped") else logging.INFO
                if fields.get("status") == "no-subs" == was:  # looked again on the schedule: no news is not a warning
                    lvl = logging.INFO
                log.log(lvl, "%s: %s%s", item.label, f"[{fields['status']}] " if "status" in fields else "",
                        fields.get("message", ""))
            return self.store.set_state(key, **fields)
        from_ms = self._from_ms.pop(rating_key, None) if trigger == "app" else None
        s = self.store.settings
        if not item.track_key:
            looking = self.lookup_state(item) == "searching"
            return st(rating_key, status="skipped", skipped_at=time.time(), message=LOOKING_UP if looking
                      else item.unmatched_reason())
        videos = self.local_videos(item)
        video = videos[0] if videos else None
        if video is None:
            return st(rating_key, status="error", message=self.no_video_message(item))
        # No facts anywhere for this title and no AI to write some: say so before looking for subtitles. Reading
        # them from inside a video reads the whole file, many gigabytes, and a title without any was told to add
        # subtitles when there was nothing to show with them.
        why_not = self._why_no_facts(item, trigger, force_generate)
        if why_not and self._nothing_known(item.track_key):
            return st(rating_key, trigger=trigger, **self._no_facts(rating_key, item, why_not))
        if trigger in ("community", "bulk-community") and (closed := cannot_write(video.parent)):
            # A whole library that can't be written to: every video's subtitles were read, hours of it, for nothing.
            # (Facts the AI writes are kept on this server and reach apps that ask it, so those aren't held up.)
            return st(rating_key, status="error", message=disk_trouble(closed) or str(closed)[:300],
                      blocked=str(video.parent), trigger=trigger)
        st(rating_key, status="working", message="Finding subtitles", started=time.time(), progress=0.05, live=None,
           trigger=trigger)
        cues = None
        for v in videos:  # any version with dialogue will do (the first may be the one without subtitles)
            try:
                cues, where = self.dialogue(v, rating_key, lambda m: st(rating_key, message=m))
                video = v
                break
            except NoSubtitles as e:
                missing = e
        if cues is None:
            track, _ = self.bundle_for_item(item, cues=[], video=video)
            if track is not None and self.placed_by_edition(item, video, track):
                return self.publish(rating_key, cues=[], cue_video=video)
            pictures = False
            for v in videos if track is not None else ():
                if self.read_pictures(v, rating_key, lambda m: st(rating_key, message=m)):
                    pictures = True
                    if self.picture_fit(track, track, v, rating_key):
                        return self.publish(rating_key, cues=[], where=PICTURES_WHERE, cue_video=v)
            if pictures and not isinstance(missing, OtherTimes):
                return st(rating_key, status="no-subs", unread=None, message=(
                    f"The only English subtitles inside {video.name} are pictures, and the times they appear don't match "
                    "these facts closely enough to place them. A text subtitle file fixes that. " + no_subs_help(item)
                    + self._still_showing(item)))
            return st(rating_key, **self._no_dialogue(rating_key, item, missing))

        original = self.store.load_track(item.track_key)
        track = None if force_generate else original
        origin = "saved"
        if track is not None and not track.get("generated"):
            # Servers before 0.3 saved a copy of the community's notes. Notes the AI wrote here are never removed,
            # even once shared: checked_wins only changes which copy is shown (they may be all a title has when
            # the community is switched off, set aside, or drops them later).
            track = original = self.drop_old_copies(item.track_key)
        if track is None and not force_generate and not self._own_facts_only():
            st(rating_key, message="Checking the community")
            asked = time.time()
            if self.community_bundle(item.track_key, cues) is not None:
                self._read_other_pictures(videos, video, rating_key, st)
                return self.publish(rating_key, cues=cues, origin="community", where=where, cue_video=video)
            if self.community_down >= asked:
                return st(rating_key, status="missing", unanswered=True, message="Couldn't reach the community facts "
                          "just now. Factrack tries again by itself.")
        if track is None:
            why_not = self._why_no_facts(item, trigger, force_generate)
            if why_not:
                return st(rating_key, **self._no_facts(rating_key, item, why_not))
            model = self.llm_factory()
            if model is None:
                return st(rating_key, **self._no_facts(rating_key, item, self._says_nothing_yet()))
            model = _Metered(model)
            st(rating_key, message="Gathering sources", progress=0.1)
            title = item.show_title if item.kind == "episode" else item.title
            episode_info = {"show": item.show_title or "", "title": item.title, "season": item.season,
                            "show_imdb": item.show_imdb, "imdb": item.imdb} if item.kind == "episode" else None
            with self._http_client() as http:
                wiki = fetch_wikipedia(item.imdb if item.kind == "movie" else None, item.title, client=http,
                                       episode=episode_info)
            web = self._web_pages(item, wiki, model, lambda **f: st(rating_key, **f))
            if wiki is None and not web:
                if model.calls:  # the web search was paid for: it counts toward the limits like any AI call
                    self.store.add_usage(time=time.time(), key=rating_key, title=item.label, calls=model.calls,
                                         chars=model.chars, manual=trigger == "manual", model=model.model)
                return st(rating_key, status="no-sources", message="No Wikipedia article found"
                          + (" and no web pages to read" if s.research_web else ""))
            sources = number_sources(([wiki] if wiki else []) + web)
            st(rating_key, message="Writing and checking facts", progress=0.2)
            log.info("%s: asking %s (%s) to write notes from %s", item.label, s.ai_provider, getattr(model, "model", "?"),
                     ", ".join(x.name for x in sources))
            started = time.time()
            # What the title already has (the community's notes, and on Regenerate the ones of yours that stay):
            # the AI is told to skip those facts, and anything that still repeats one is dropped below.
            have = [n for b in self.community_bundles(item.track_key) for n in b.get("notes") or [] if isinstance(n, dict)]
            if force_generate:
                community_ids = {n.get("id") for n in have}
                keep = self._kept_notes(original, community_ids)
                have.extend(keep)
            episode = {"season": item.season, "episode": item.episode} if item.kind == "episode" else None

            def bundle(notes, ranked_ids=None):
                return build_track(notes, cues, item.show_imdb if episode else item.imdb,
                                   item.show_tmdb if episode else item.tmdb, title,
                                   getattr(model, "model", "unknown"), episode=episode,
                                   tvdb=item.show_tvdb if episode else None, ranked_ids=ranked_ids)

            parts = live_parts(cues, from_ms, "episode" if episode else "film")
            accepted, rejected, ranks, covered = [], [], [], []
            try:
                for i, (part_cues, part, share, span) in enumerate(parts):
                    base, step = 0.2 + 0.75 * i / len(parts), 0.75 / len(parts)
                    budget = s.max_notes if len(parts) == 1 else \
                        max(3, round(s.max_notes * share)) if i == 0 else max(1, s.max_notes - ranks[0][1])
                    def progress(m, base=base, step=step):
                        st(rating_key, message=(f"Part {i + 1} of {len(parts)}: " if len(parts) > 1 else "") + m,
                           progress=round(base + (step / 2 if m.startswith("Fact-checking") else 0), 2))
                    got, bad = generate_notes(
                        model, item.label, part_cues, sources, max_notes=budget, verify=s.verify_notes,
                        min_gap_ms=s.min_gap_s * 1000, log=progress,
                        covered=[str(n.get("text") or "") for n in have if n.get("text")] + [n.text for n in accepted],
                        part=part, first_id=len(accepted) + len(rejected) + 1, placed_ms=[n.start_ms for n in accepted],
                    )
                    repeats = [n for n in got if any(same_note_fact({"text": n.text, "start_ms": n.start_ms}, h) for h in have)]
                    for n in repeats:
                        n.rejected = "repeats a fact this title already has"
                    got = [n for n in got if n not in repeats]
                    accepted, rejected = accepted + got, rejected + bad + repeats
                    ranks.append(([n.id for n in sorted(got, key=lambda n: n.id)], budget))
                    covered.append(span)
                    if not force_generate and i < len(parts) - 1:  # show these now: the viewer may be watching already
                        partial = bundle(accepted, interleave([r for r, _ in ranks]))
                        if not self.store.replace_if_current(item.track_key, original, partial):
                            self.store.add_usage(time=time.time(), key=rating_key, title=item.label, calls=model.calls,
                                                 chars=model.chars, manual=trigger == "manual", model=model.model)
                            return self._newer_notes(rating_key)
                        original = partial
                        st(rating_key, progress=round(base + step, 2),
                           live={"notes": len(accepted), "covered": covered, "parts": len(parts), "done": i + 1},
                           message=f"{len(accepted)} facts ready from {clock(span[0])} to {clock(span[1])}. "
                                   "Writing facts for the rest now.")
            except Exception as e:
                log.exception("%s: the AI call failed", item.label)
                if model.calls:  # what was spent counts toward the limits, finished or not
                    self.store.add_usage(time=time.time(), key=rating_key, title=item.label, calls=model.calls,
                                         chars=model.chars, manual=trigger == "manual", model=model.model)
                kept = f" The {len(accepted)} facts written before that are kept." if accepted else ""
                return st(rating_key, status="error", message=llm_mod.explain(e) + kept, live=None)
            log.info("%s: AI kept %d notes and dropped %d in %.0f s (%d calls)", item.label, len(accepted), len(rejected),
                     time.time() - started, model.calls)
            track = bundle(accepted, interleave([r for r, _ in ranks]) if len(parts) > 1 else None)
            track["rejected"] = [
                {"text": n.text, "reason": n.rejected, "evidence": n.evidence} for n in rejected
            ]
            origin = "generated"
            self.store.add_usage(time=time.time(), key=rating_key, title=item.label, calls=model.calls,
                                 chars=model.chars, manual=trigger == "manual", model=model.model)

            if force_generate:  # Regenerate replaces only the AI's earlier notes: yours, imports and edits stay
                reserved = community_ids | set(self.store.load_layer(item.track_key).get("hidden") or [])
                track = self._keep_yours(track, original, keep, reserved)
            if not self.store.replace_if_current(item.track_key, original, track, backup=force_generate):
                return self._newer_notes(rating_key)
        # An ordinary refresh only publishes. Rewriting its earlier snapshot here could undo a newer edit.
        if origin == "generated" and not s.auto_publish:
            total = len(track.get("notes", []))
            if not total:
                return st(rating_key, status="no-sources", live=None, finished=time.time(), message=NONE_PROVED)
            return st(rating_key, status="review", progress=1, live=None, origin=origin, notes=0, available=total,
                      unchecked=count_unchecked(track), community_print=self.community_print(item.track_key),
                      community_ids=self.community_ids(item.track_key), subtitles=where, finished=time.time(),
                      message=f"{total} new fact{' is' if total == 1 else 's are'} ready to review. Press {send_label(item)} to show them.")
        self._read_other_pictures(videos, video, rating_key, st)
        # Notes already saved here keep the origin the title showed ("written by AI", "edited here"...) when a
        # scheduled check or a setting rewrites the subtitles.
        return self.publish(rating_key, cues=cues, origin=None if origin == "saved" else origin, where=where, cue_video=video)

    @staticmethod
    def _kept_notes(old: dict | None, community_ids: set) -> list[dict]:
        if not old:
            return []
        generated = old.get("generated") or {}
        edited = edited_ids(old)
        return [n for n in old.get("notes") or [] if not generated or n.get("origin") != "ai"
                or n.get("reviewed") is True or n["id"] in edited or n["id"] in community_ids
                or n["id"].startswith("imp-")]

    @staticmethod
    def _keep_yours(fresh: dict, old: dict | None, keep: list[dict], reserved: set) -> dict:
        """Keep reviewed and edited notes intact. Only new notes may be renumbered."""
        kept = {n["id"] for n in keep}
        taken = reserved | kept | {n["id"] for n in fresh["notes"]}
        renamed = {}
        i = 1
        for n in fresh["notes"]:
            if n["id"] in reserved or n["id"] in kept:
                while f"n{i:02}" in taken:
                    i += 1
                renamed[n["id"]] = f"n{i:02}"
                n["id"] = f"n{i:02}"
                taken.add(n["id"])
        order = [i for i in (old or {}).get("official") or [] if i in kept]
        fresh["official"] = order + [renamed.get(i, i) for i in fresh["official"]]
        fresh["notes"] = sorted(keep + fresh["notes"], key=lambda n: n["start_ms"])
        # Preserve local protection across further runs even if a repository goes offline.
        if kept:
            fresh["generated"]["edited_ids"] = sorted(kept)
        return fresh

    UNREAD_TRIES = 3  # a damaged video fails every time, and each try can read all of it

    def _no_dialogue(self, key: str, item: PlexItem, why: Exception) -> dict:
        """The state of a title with no dialogue to time its facts to. Subtitles that couldn't be read (a disk that
        didn't answer for a moment) are tried again by the scheduled check, a few times: in media folders it
        otherwise looks again only once the title's files change."""
        tries = (self.store.get_state(key).get("unread") or 0) + 1 if isinstance(why, UnreadSubtitles) else None
        again = tries is not None and tries < self.UNREAD_TRIES
        near = next(((v, p) for v in self.local_videos(item) if (p := named_otherwise(v, self._ours))), None)
        help_ = no_subs_help(item) if not near else (
            f"{near[1].name} is in the same folder, but its name doesn't match the video's. If it's the English subtitles "
            f"of this copy, rename it to {near[0].stem}.en{near[1].suffix}.")
        # Versions before 0.8 timed facts to a file whose times "don't match the video's own subtitles", and said so
        gone = (isinstance(why, OtherTimes) and "don't match the video's own" in (self.store.get_state(key).get("subtitles") or "")
                and self._withdraw_files(item))
        return dict(status="no-subs", progress=1, unread=tries, **(dict(sidecar=None, subtitles=None) if gone else {}), message=(
            f"{str(why).removesuffix(' Add an .srt next to it.') if near else why} "
            + ("Factrack tries again by itself. " if again else "") + help_
            + self._still_showing(item)))

    def _timed_copy(self, key: str, item: PlexItem, videos: list[Path]) -> tuple[Path | None, dict | None, list]:
        """The copy whose dialogue times this title's facts, with those facts and that dialogue. Without dialogue
        beside any copy: one the edition in its name or its picture subtitles can place, else None."""
        first, cues = self.bundle_for_item(item, video=videos[0])
        if first is None or cues:
            return videos[0], first, cues
        for v in videos[1:]:
            track, cues = self.bundle_for_item(item, video=v)
            if track is not None and cues:
                return v, track, cues
        if self.placed_by_edition(item, videos[0], first):
            return videos[0], first, []
        return next((v for v in videos if self.picture_fit(first, first, v, key)), None), first, []

    def _keeps_its_times(self, video: Path, item: PlexItem, track: dict, previous: dict | None,
                         intact: bool = True) -> Path | None:
        """The facts file of a copy without dialogue (another copy of the title has some) that was timed to subtitles
        this copy had once. It stays, for the reason _keep_as_written gives. None for a file at the community's own
        times written before 0.7, as such a copy got when it never had any, and for one timed to another copy.
        (`intact`: the files are as this version left them.)"""
        if len(cuts(track)) > 1 or self.picture_fit(track, track, video, item.rating_key):
            return None
        place = self._video_id(video)
        noted = intact and any(isinstance(st, dict) and isinstance(st.get("copies"), dict) and place in st["copies"]
                               for st in list(self.store.state.values()))
        codes = self._new_code_for(item, previous, video)
        facts, _ = self._track_codes(item, video)
        given = {n.get("start_ms") for n in track.get("notes") or []}
        for code in [facts, *(c for c, now in codes.items() if now == facts and c != facts)]:
            path = video.with_name(f"{video.stem}.{code}.srt")
            try:
                if (not self._owned(path) or not (lines := read_srt(path)) or not noted and lines[0].start_ms in given
                        or self._another_copy(video, [path], False)):
                    continue
                with self._sidecar_lock:
                    for was, now in codes.items():
                        if was != now and self._owned(p := video.with_name(f"{video.stem}.{was}.srt")):
                            self._move_own(p, video, now)
            except OSError:
                continue
            if "." in facts and not self.store.settings.sub_names_used:
                self.store.update_settings(sub_names_used=True)
            return video.with_name(f"{video.stem}.{facts}.srt")
        return None

    def _keep_as_written(self, key: str, item: PlexItem, video: Path) -> dict:
        """Nothing says when this title's facts belong on this copy any more: its subtitles were deleted, or can't be
        read just now. Its files stay as they are. Written again they would get the community's own times, which are
        right only for the copy those were taken from. The scheduled check looks for subtitles again."""
        why = self._why_none.pop(key, None) or NoSubtitles(f"No English text subtitles found for {video.name}.")
        log.info("%s: no subtitles to time its facts to now; its files stay as they are", item.label)
        return self.store.set_state(key, nosubs_stamp=None, **self._no_dialogue(key, item, why))

    def _copies(self, item: PlexItem, sync: dict | None = None) -> dict[str, list]:
        """Which copy of each video a title's files are being written for: its size, its length where that has been
        read, and when. Kept by the video's place, which stays the same under another media server. None for a copy
        that got no files (`sync`: see write_sidecars)."""
        was = self.store.get_state(item.rating_key).get("copies")
        out = dict(list(was.items())[-8:]) if isinstance(was, dict) else {}  # (a part that is away just now keeps its files)
        for video in self.local_videos(item):
            try:
                out[self._video_id(video)] = [video.stat().st_size, known_duration_ms(video), int(time.time())]
            except OSError:
                continue
            if video.name in ((sync or {}).get("untimed") or ()):
                del out[self._video_id(video)]
        return out

    @staticmethod
    def _video_id(video: Path) -> str:
        return hashlib.sha256(str(video).encode("utf-8", "surrogateescape")).hexdigest()[:16]

    @staticmethod
    def _timed_by_nothing(state: dict) -> bool:
        """Did 0.6.1 write this title's files again, after a change in Settings, when its subtitles were gone? They
        hold the community's own times then, seconds or whole scenes off on another copy. (A whole number for the
        speed: nothing was compared with it. 0.7 never does this, and notes the copies it writes for.)"""
        fit = state.get("sync")
        return (isinstance(fit, dict) and "copies" not in state and bool(fit.get("notes")) and fit.get("anchored") == 0
                and type(fit.get("speed")) is int)

    OTHER_COPY_SIZE, OTHER_COPY_MS = 0.02, 1500  # a file only tagged, or given another cover, is still the same copy

    def _another_copy(self, video: Path, ours: list[Path], untimed: bool) -> bool:
        """Is this another encode or cut than the one its files (`ours`) were timed to? Radarr saves a better copy
        under the same name. (`untimed`: before 0.7 they were timed to none, see _timed_by_nothing.)"""
        place = self._video_id(video)
        # (the title can be listed by another media server since, which knows nothing of what was written then)
        known = [was for st in list(self.store.state.values()) if isinstance(st, dict) and isinstance(st.get("copies"), dict)
                 and isinstance(was := st["copies"].get(place), list) and len(was) == 3
                 and type(was[0]) is int and type(was[2]) is int]
        if not known:  # written before 0.7: a video saved long after its facts can't be the one they were timed to
            return untimed or max(p.stat().st_mtime for p in ours) + 3600 < video.stat().st_mtime <= time.time()
        size_then, length_then, _ = max(known, key=lambda was: was[2])
        size = video.stat().st_size
        if size == size_then or not (length := self._file_length(video)):
            return False
        if type(length_then) is int:
            return abs(length - length_then) > self.OTHER_COPY_MS
        return abs(size - size_then) > self.OTHER_COPY_SIZE * max(size, size_then)

    def _clear_replaced(self, item: PlexItem) -> None:
        """A title without dialogue to time its facts to keeps the files it has, except beside a video that was
        replaced by another copy since: they hold that one's times, seconds or whole scenes away from this one's."""
        gone = 0
        with self._sidecar_lock:
            beside = {video: [p for code in self._all_codes(video)
                              if self._owned(p := video.with_name(f"{video.stem}.{code}.srt"))]
                      for video in self.local_videos(item)}
            every = {str(p) for ours in beside.values() for p in ours}
            untimed = bool(every) and any(isinstance(st, dict) and st.get("sidecar") in every and self._timed_by_nothing(st)
                                          for st in list(self.store.state.values()))
            for video, ours in beside.items():
                if ours and self._another_copy(video, ours, untimed):
                    for p in ours:
                        self._remove_own(p)
                    gone += len(ours)
        if gone:
            log.info("%s: its video was replaced by another copy, without subtitles to time the facts to: removed %d "
                     "subtitle file%s", item.label, gone, "" if gone == 1 else "s")
            self.refresh_in_app(item)

    def _still_showing(self, item: PlexItem) -> str:
        """For a title that had facts and has lost its dialogue subtitles: its files from before are still there,
        so players still show them. Say so, next to "No subtitles found"."""
        try:
            self._clear_replaced(item)
            return " The facts written earlier still show in your player." if self.own_sidecars(item) else ""
        except OSError:
            return ""

    def send(self, rating_key: str, **kwargs) -> dict:
        """publish(), by the rule Get facts follows: a title's files need dialogue to time them to (any copy's will
        do), or a cut map that names this edition. Without either, files written before stay as they are."""
        item = self.items[rating_key]
        videos = self.local_videos(item)
        if videos and not kwargs.get("cues"):
            kwargs.pop("cues", None)
            for video in videos:
                track, cues = self.bundle_for_item(item, video=video)
                if track is None or self.placed_by_edition(item, video, track):
                    break
                if not cues and self.picture_fit(track, track, video, rating_key):
                    return self.publish(rating_key, cues=[], cue_video=video, where=PICTURES_WHERE, **kwargs)
                if cues:
                    return self.publish(rating_key, cues=cues, cue_video=video, **kwargs)
            else:
                return self._keep_as_written(rating_key, item, videos[0])
        return self.publish(rating_key, **kwargs)

    def publish(self, rating_key: str, cues=None, origin: str | None = None, where: str | None = None,
                cue_video: Path | None = None) -> dict:
        """Write a title's notes (its own, plus community notes unless Source is Server) next to every copy of the
        video, and ask the media app to pick them up."""
        item = self.items[rating_key]
        s = self.store.settings
        videos = self.local_videos(item)
        if cue_video is None and videos:
            cue_video = videos[0]
        look = self._look()
        # What the community says is noted as it was before its facts are read, like the files (_stamp_read): a
        # correction, or a title withdrawn, while the files were being written counted as shown already, for good.
        began = self._forgotten
        print_, ids = (self.community_print(item.track_key), self.community_ids(item.track_key)) if item.track_key else ("", [])
        own = self.own_print(item.track_key)
        self._tell_same_title(item, own)
        track, cues = self.bundle_for_item(item, cues=cues, video=cue_video)
        if track is None:
            return self.store.set_state(rating_key, own=own, **self._no_facts(
                rating_key, item, self._own_not_shown(item.track_key) or "No facts to show yet."))
        if not videos:
            return self.store.set_state(rating_key, status="error", message=self.no_video_message(item))
        try:
            srt, sync = self.write_sidecars(videos, track, rating_key, vars(s), cues=cues, cue_video=cue_video)
        except BeingWatched:
            state = self.store.get_state(rating_key)
            was = state.get("before") if state.get("status") in ("queued", "working") else state.get("status")
            log.info("%s: someone is watching it; its files are written afterwards", item.label)
            return self.store.set_state(rating_key, status=was if was in ("ready", "empty") else "new", progress=1,
                                        after_viewing=True, message=WAITS_FOR_VIEWER)
        except HandEdited as e:  # the title is as its owner left it: said plainly, not as an error
            log.info("%s: %s", item.label, e)
            # What was looked at is noted like for any other title: without it, every look at the title's page and
            # every check found "something new" and queued it again.
            return self.store.set_state(rating_key, status="ready", progress=1, message=str(e),
                                        track_key=item.track_key, files=list(item.files), look=look, wrote=self._written(item),
                                        stamp=self._stamp_read(rating_key, item),
                                        copies=self.store.get_state(rating_key).get("copies") or self._copies(item),
                                        community_print=print_, community_ids=ids, own=own)
        except FileExistsError as e:
            log.warning("%s: %s", item.label, e)
            return self.store.set_state(rating_key, status="error", message=str(e))
        now = self.items.get(rating_key)
        if now is not None and now is not item and now.files != item.files:
            self._clear_beside_gone(rating_key, now, item.files)  # its video moved while these were being written
        if item.track_key and not self._read_whole(item.track_key, began):
            print_ = "?"  # (the next check writes them again)
        refreshed = self.refresh_in_app(item)
        origin = origin or self.store.get_state(rating_key).get("origin") or "saved"
        # Once every note shown is the community's own (ours gave way to their checked copies, or were removed), the
        # status line says so: "written by AI" over 28 checked community notes sent people looking for a problem.
        theirs = set(ids)
        ours = {n.get("id") for n in checked_wins(self.store.load_track(item.track_key) or {},
                                                  self.community_bundles(item.track_key)).get("notes") or []}
        shown_ids = [n.get("id") for n in track.get("notes") or []]
        if shown_ids and all(i in theirs and i not in ours for i in shown_ids):
            origin = "community"
        total = len(track.get("notes", []))
        shown = sync["notes"]
        hidden = len(sync["hidden"])
        msg = showing(shown, total, s.notes_level, origin, hidden)
        msg += self._says_untimed(sync) if shown else self._none_chosen(track)
        if not refreshed:
            msg += DIDNT_LOOK.format(app=item.app)
        log.info("%s: %s", item.label, msg)
        fields = dict(status="ready" if shown else "empty", origin=origin, notes=shown, available=total,
                      track_key=item.track_key,  # which title the files hold: a match fixed later is noticed
                      files=list(item.files),  # and beside which video files: an upgraded copy is noticed
                      stamp=self._stamp_read(rating_key, item),  # and what they were fitted to: one saved over the old is too
                      copies=self._copies(item, sync), look=look, wrote=self._written(item),
                      unchecked=sync.get("unchecked", count_unchecked(track)),
                      community_print=print_, community_ids=ids, own=own, sidecar=str(srt), sync=sync, message=msg,
                      unread=None, tell_app=None if refreshed else True, finished=time.time(), progress=1)  # not the last step's 0.57 on a finished title
        if where:
            fields["subtitles"] = where
        return self.store.set_state(rating_key, **fields)

    def own_print(self, track_key: str | None) -> str:
        """This server's own facts for a title and those hidden here, told by file time. Empty when it has neither."""
        try:
            path = self.store.track_path(track_key) if track_key else None
        except KeyError:
            path = None
        stamps = (self._stamp(path), self._stamp(path.with_suffix(".layer"))) if path else (0, 0)
        return "{}-{}".format(*stamps) if any(stamps) else ""

    def own_changed(self, key: str, item: PlexItem) -> bool:
        """This server's own facts were changed since the title's files were written."""
        return (self.store.settings.notes_source != "community"
                and self.store.get_state(key).get("own", now := self.own_print(item.track_key)) != now)

    def _tell_same_title(self, item: PlexItem, own: str) -> None:
        """The same film in two libraries (4K beside 1080p) is two titles to the media app and shares its facts. One
        edited, hidden or written by the AI on one title's page never reached the player for the other."""
        if self.store.get_state(item.rating_key).get("own", "") == own or self.store.settings.notes_source == "community":
            return
        for other in self.title_groups().get(item.track_key, ()):
            if (key := other.rating_key) != item.rating_key:
                state = self.store.get_state(key)
                if state.get("own", "") != own and state.get("status") in ("ready", "empty", "missing"):
                    self.enqueue(key, "community")

    def _none_chosen(self, bundle: dict) -> str:
        """For a title that has facts and shows none: which choice in Settings leaves them all out, if one does."""
        if not bundle.get("notes") or self.playable(bundle)["notes"]:
            return ""
        left = lambda **k: self.playable(bundle, "all", "maximalist", **k)["notes"]  # noqa: E731
        if not left(categories=[], spoilers=True):
            return f". None of them are in the fact language in Settings ({self.store.settings.notes_lang})"
        if not left(categories=[]):
            return ". They all give something away, and Show spoilers is off in Settings"
        return "" if left() else ". None of them are of the kinds chosen in Settings"

    def playable(self, bundle: dict, which: str | None = None, level: str | None = None,
                 lang: str | None = None, categories: list | None = None, spoilers: bool | None = None) -> dict:
        """What a player shows: the server's chosen set, level, language, categories and spoiler choice unless the
        caller picks."""
        s = self.store.settings
        which, level = fill_mod.pick(which or s.notes_set, level or s.notes_level)
        return playable(bundle, which, level, lang or s.notes_lang,
                        s.notes_categories if categories is None else categories,
                        s.notes_spoilers if spoilers is None else spoilers)

    def _receipt(self, path: Path) -> Path:
        key = hashlib.sha256(str(path.absolute()).encode("utf-8", "surrogateescape")).hexdigest()
        return self.store.root / "sidecars" / key

    def _owned(self, path: Path) -> bool:
        # A prefix, even the default icon, can appear in ordinary dialogue.
        try:
            if path.is_symlink() or not path.is_file():
                return False
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest().encode()
            try:
                # One digest per line: while a file is being replaced its receipt names the old and the new content,
                # so a full disk or a crash between the two writes never leaves a file of ours looking like someone
                # else's.
                receipt = self._receipt(path)
                return not receipt.is_symlink() and digest in receipt.read_bytes().split()
            except FileNotFoundError:
                # No receipt for this place, but these exact bytes are ours: the file moved here with its video (a
                # renamed or moved folder, Radarr or Sonarr moving a title, a new media path or folder mapping).
                # Without this, its title showed an error and kept its old notes once they changed.
                # A dialogue + facts file with no fact to show has the same bytes as clean subtitles: under a name that
                # isn't one of ours, that's the owner's own Film.srt. It was never read again, and cleared away.
                return self._has_moved_receipt(digest) and (self._our_name(path) or self._shows_a_fact(data, digest))
        except OSError:
            return False

    def _our_name(self, path: Path) -> bool:
        """Does the name say it's Factrack's: the track's name, or a code that is no language? One that is, chosen in
        Settings for a player that asks for it, can be on the owner's own subtitles too, and so can und."""
        if re.search(rf"\.({re.escape(FACTS_NAME)}|{re.escape(BOTH_NAME)})(\.[a-z0-9]+)?\.srt$", path.name):
            return True
        return any(path.name.endswith(f".{c}.srt") for c in self._all_codes() if c in ("zxx", "mis"))

    def _shows_a_fact(self, data: bytes, digest: bytes) -> bool:
        """...or its words: no dialogue has Factrack's own sign in it. With another sign before each fact, or none
        (Settings: a "-" or a "♪" is in most subtitles), the record of the file says it: three times the same digest,
        twice for one without facts (write_sidecar). Once, by an earlier version, says nothing. An empty file is nobody's
        dialogue."""
        if not data.strip() or OWN_SIGN.encode() in data:
            return True
        with self._receipt_lock:
            return any(len(p.read_bytes().split()) == 3 for p in (self._receipts_by_digest or {}).get(digest, ()) if p.is_file())

    @staticmethod
    def _committed_digest(receipt: Path) -> bytes | None:
        # Two hashes protect a write in progress at its original path. Neither is proof
        # that we wrote a file at another path, even after an interrupted upgrade.
        try:
            if receipt.is_symlink() or not receipt.is_file():
                return None
            said = set(receipt.read_bytes().split())
            return data if len(said) == 1 and re.fullmatch(rb"[0-9a-f]{64}", data := said.pop()) else None
        except OSError:
            return None

    def _has_moved_receipt(self, digest: bytes) -> bool:
        """Index possible moves once. Check the current receipt before trusting a match."""
        with self._receipt_lock:
            if self._receipts_by_digest is None:
                index: dict[bytes, set[Path]] = {}
                try:
                    for receipt in (self.store.root / "sidecars").iterdir():
                        if re.fullmatch(r"[0-9a-f]{64}", receipt.name):
                            if key := self._committed_digest(receipt):
                                index.setdefault(key, set()).add(receipt)
                except FileNotFoundError:
                    pass  # the first output hasn't been written yet
                self._receipts_by_digest = index
            return any(self._committed_digest(p) == digest for p in self._receipts_by_digest.get(digest, ()))

    def _noted(self, path: Path) -> bool:
        """Is there a record of this file being ours? One that came out empty or cut off (the power went before it was on
        the disk) is no record: its file counted as edited by hand, and was never written again."""
        receipt = self._receipt(path)
        try:
            data = receipt.read_bytes()
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return (data.strip() == FROM_BEFORE.encode() or receipt.is_symlink()
                or any(re.fullmatch(rb"[0-9a-f]{64}", d) for d in data.split()))

    def _change_receipt(self, receipt: Path, text: str | None) -> None:
        with self._receipt_lock:
            index = self._receipts_by_digest
            before = self._committed_digest(receipt) if index is not None else None
            if text is None:
                receipt.unlink(missing_ok=True)
            else:
                write_replacing(receipt, text, durable=True)
            if index is None:
                return
            if before is not None and before in index:
                index[before].discard(receipt)
                if not index[before]:
                    del index[before]
            if text and (now := self._committed_digest(receipt)):
                index.setdefault(now, set()).add(receipt)

    def _write_receipt(self, path: Path, text: str) -> None:
        self._keep_moved_record(path)
        self._change_receipt(self._receipt(path), text)

    def _keep_moved_record(self, path: Path) -> None:
        """A folder moved elsewhere ("Movies" to "4K"), and another copy saved where it was: the new file's record took
        the place of the old one's, the only proof that the files in the moved folder are ours. That title showed an
        error for good, and its facts were never brought up to date. Their record stays, under a name of its own: also when
        the new file is the same, since it may be written differently before anyone finds the moved one."""
        was = self._receipt(path)
        try:
            if os.path.lexists(path) or not (digest := self._committed_digest(was)):
                return
            kept = was.with_name(hashlib.sha256(b"moved:" + digest).hexdigest())
            if not kept.exists():
                self._change_receipt(kept, was.read_text())
        except OSError as e:  # (a full disk: the write that follows says so)
            log.debug("Couldn't keep the record of %s: %s", path.name, e)

    _SUBTITLE_CONFLICT = "already exists and isn't a Factrack file we can verify"

    def _refuse_to_replace(self, path: Path) -> None:
        try:
            path.lstat()
        except FileNotFoundError:
            return
        if not self._owned(path) and not (self._empty(path) and not self._noted(path)):
            if path.is_file() and not path.is_symlink() and self._noted(path):
                if self._receipt(path).read_bytes().strip() == FROM_BEFORE.encode():
                    raise HandEdited(f"{path.name} is from an earlier install of Factrack or was edited by hand, and "
                                     "has words this one doesn't know, so it's left as it is. To replace it, open "
                                     "this title and press Use Factrack's facts again.")
                # Factrack wrote a file here and it has been changed since: the owner's own edit, not a fault.
                raise HandEdited(f"{path.name} was edited by hand, so Factrack leaves it as it is. To get "
                                 "Factrack's facts back, open this title and press Use Factrack's facts again.")
            raise FileExistsError(f"{path.name} {self._SUBTITLE_CONFLICT}, so it was left alone. "
                                  "Choose unused subtitle codes in Settings > Display and save to retry.")

    @staticmethod
    def _empty(path: Path) -> bool:
        """An empty file with no receipt (an earlier version's first write, cut short by a full disk) holds nothing to
        protect. One of ours that someone emptied still has its receipt, and stays protected as their edit."""
        try:
            return not path.is_symlink() and path.is_file() and path.stat().st_size == 0
        except OSError:
            return False

    def _adopt_legacy(self, path: Path, expected: str) -> None:
        # Never infer ownership from a prefix. Preserve a byte-for-byte copy
        # before adopting an exact historical render, and never reset an
        # existing receipt (the viewer may have edited the file).
        receipt = self._receipt(path)
        if self._noted(path) or path.is_symlink() or not path.is_file():
            return
        data = expected.encode("utf-8")
        try:
            if not data.strip() or path.read_bytes() != data:
                return
        except FileNotFoundError:  # deleted this moment, or a drive still answering for a name that is gone
            return
        receipt.parent.mkdir(exist_ok=True)
        if self._has_moved_receipt((digest := hashlib.sha256(data).hexdigest()).encode()):
            # Known to be ours: it moved here with its folder. A copy of each was kept for good, hundreds of MB for a
            # large library whose folder got another name.
            self._write_receipt(path, digest)
            return
        backup = receipt.with_suffix(".legacy")
        if not backup.exists():
            with backup.open("xb") as stream:
                stream.write(data)
        if backup.read_bytes() == data:
            self._write_receipt(path, hashlib.sha256(data).hexdigest())

    def _says_the_same(self, path: Path, content: str) -> bool:
        """Dialogue without a fact, and the file there has exactly that: the owner's own subtitles, under the code
        chosen in Settings (en) while the title shows no facts. There is nothing to write, and the file isn't ours."""
        try:
            return (path.is_file() and path.read_bytes() == content.encode("utf-8") and not self._our_name(path)
                    and not self._owned(path))
        except OSError:
            return False

    def _every_fact(self, bundle: dict, key: str | None) -> list[dict]:
        """Every fact known here that a title's files can hold: also those left out of `bundle` because this copy lacks
        their scene, and those of the other episodes in the same file."""
        item = self.items.get(key) if key else None
        titles = {item.track_key} if item else set()
        if item and item.kind == "episode":
            titles |= {it.track_key for _, it in self.titles_with(item.files) if it.kind == "episode"}
        found = [bundle]
        for track_key in titles - {None}:
            found += [self.store.load_track(track_key) or {}, *self.community_bundles(track_key)]
        return [n for b in found for n in b.get("notes") or [] if isinstance(n, dict)]

    def _take_over(self, path: Path, content: str, bundle: dict, cues, key: str | None = None) -> None:
        """Files an earlier install of Factrack wrote, when its settings folder is gone: a container made again, a new
        machine, the Jellyfin plugin before. Every title of the library ended in an error, for good. A file counts as
        Factrack's when it is what would be written anyway, or when it shows this title's own facts, word for word: a
        symbol at the start of a line proves nothing. One with words that are neither a known fact nor dialogue may
        have been edited by hand, or hold facts only that install had. It counts as edited: never written over, and
        the title's page offers to replace it."""
        try:
            if path.is_symlink() or not path.is_file() or self._noted(path) or self._owned(path):
                return
            if path.stat().st_size > 5_000_000:
                return
            data = path.read_bytes()
        except OSError:
            return
        if data != content.encode("utf-8"):
            plain = lambda t: " ".join(re.findall(r"[^\W_]+", t.casefold()))  # noqa: E731
            texts = [plain(t) for n in self._every_fact(bundle, key) for t in _all_words(n)]
            spoken = " ".join(plain(c.text) for c in cues or [])
            there = parse_srt(data.decode("utf-8-sig", "replace"))
            whole = " ".join(plain(c.text) for c in there)
            # (ten words are within a fact's first page; one that opens with a line of the film proves nothing)
            openings = {" ".join(t.split()[:10]) for t in texts if len(t.split()) >= 6}
            if not any(o in whole and o not in spoken for o in openings):
                return
            known = " | ".join([t + " " + plain(UNCHECKED_LABEL) for t in texts] + [spoken])
            if any(plain(line) not in known for c in there for line in c.lines):
                self._receipt(path).parent.mkdir(exist_ok=True)
                self._write_receipt(path, FROM_BEFORE)
                return
            log.info("%s was written by an earlier install of Factrack; going on with it", path.name)
        self._receipt(path).parent.mkdir(exist_ok=True)
        self._write_receipt(path, hashlib.sha256(data).hexdigest())

    @staticmethod
    def placed_by_edition(item: PlexItem, video: Path, track: dict) -> bool:
        """Can this copy's facts be timed without dialogue? Only when the track maps the edition it says it is."""
        return len(cuts(track)) > 1 and pick_cut(track, edition_name(video) or item.extra.get("edition")) is not None

    def write_sidecars(self, videos: list[Path], bundle: dict, rating_key: str | None, previous: dict | None,
                       cues=None, cue_video: Path | None = None) -> tuple[Path, dict]:
        """Every copy of a title gets its own files: each version (4K, 1080p...) its own fit, and a film split into
        parts (pt1, pt2) one fit over all its parts, cut at the part boundaries. Returns the file and fit of the copy
        whose dialogue timed the facts (the first copy, unless that one has no subtitles and another has: the title
        said "Showing 1 of 43 facts" for the copy without subtitles while the other showed 12). A copy without
        subtitles borrows those of one that runs exactly as long. Failing that it gets no facts, as a title with that
        copy alone would: at the community's own times they came up seconds or whole scenes off."""
        known = self._known_parts(rating_key)
        first, unplaced, timed = None, unplaced_parts(videos, known), None
        item = self.items.get(rating_key) if rating_key else None
        if item and self._would_move_tracks(item, videos) and self.being_watched(item):
            raise BeingWatched
        # (copies are only held to this when one of them has times that something vouches for)
        strict = bool(item and cue_video and len(videos) > 1 and len(cuts(bundle)) == 1
                      and (cues or self.picture_fit(bundle, bundle, cue_video, rating_key)))
        wrote = self.store.get_state(rating_key).get("wrote") if strict else None
        intact = not wrote or wrote == self._written(item)  # (0.6.1, gone back to for a while, may have written them)
        untimed: list[str] = []
        groups = stacked(videos, known)
        timers = [g[0] for g in groups if len(g) == 1 and g[0] not in unplaced] if strict else []
        timers.sort(key=lambda v: v != cue_video)

        def borrowed(video: Path, length: int | None) -> list:
            for other in timers if length else ():
                if other != video and abs((self._file_length(other) or 0) - length) <= self.OTHER_COPY_MS and (
                        lines := cues if other == cue_video else self.bundle_for_item(item, video=other)[1]):
                    return lines
            return []

        for group in groups:
            current = bundle
            dialogue = cues if group[0] == cue_video else None
            if item and cue_video and group[0] != cue_video and group[0] not in unplaced:
                # The first file's merge may omit scenes that exist in this version.
                current, dialogue = self.bundle_for_item(item, video=group[0])
                if current is None:
                    raise OSError("The facts changed while writing subtitle files. Try again.")
            if len(group) > 1:
                done = self.write_parts(group, current, rating_key, previous,
                                        borrowed=borrowed if strict and cue_video not in group else None)
                if done is None:
                    untimed.append(group[0].name)
                    continue
                first = first or done
                if cue_video in group and cues:
                    timed = done
                continue
            for video in group:
                if video in unplaced:  # cd3 with no cd2: not the whole film's notes at the whole film's times
                    track = self.playable(bundle)
                    self.write_sidecar(video, bundle, rating_key=rating_key, previous=previous,
                                       fitted=(dict(track, notes=[]), {"notes": 0, "anchored": 0, "hidden": [], "speed": 1}))
                    continue
                together = self._episodes_in(video, rating_key)
                alone = strict and not dialogue and video != cue_video
                if alone and (lines := borrowed(video, self._file_length(video))):
                    current, dialogue = self.bundle_for_item(item, cues=lines, video=video)
                    alone = False
                if (item and not dialogue and video != cue_video and len(together) < 2
                        and (kept := self._keeps_its_times(video, item, current, previous, intact))):
                    was = self.store.get_state(rating_key).get("sync")
                    done = kept, was or {"notes": 0, "anchored": 0, "hidden": [], "speed": 1}
                elif alone and not self.picture_fit(current, current, video, rating_key):
                    self._clear_untimed(video)
                    untimed.append(video.name)
                    continue
                elif len(together) > 1:  # one file holding two episodes (S01E01-E02): both episodes' notes, in order
                    done = self.write_episodes(video, together, current, rating_key, previous, dialogue)
                else:
                    done = self.write_sidecar(video, current, dialogue, rating_key=rating_key, previous=previous)
                first = first or done
                if video == cue_video and (cues or done[1].get("pictures")):
                    timed = done
        path, stats = timed or first
        return path, {**stats, "untimed": untimed} if untimed else stats

    def _clear_untimed(self, video: Path) -> None:
        """Nothing times the facts to this copy: files of ours beside it go."""
        with self._sidecar_lock:
            for code in self._all_codes(video):
                if self._owned(path := video.with_name(f"{video.stem}.{code}.srt")):
                    self._remove_own(path)

    @staticmethod
    def _says_untimed(sync: dict) -> str:
        """For a title with several copies: which of them show nothing, and what helps."""
        names = sync.get("untimed") or []
        if not names:
            return ""
        return (f". {names[0]} shows none: it has no English subtitles to time them to" if len(names) == 1 else
                f". {len(names)} other copies show none: they have no English subtitles to time them to")

    def _would_move_tracks(self, item: PlexItem, videos: list[Path]) -> bool:
        """Jellyfin numbers a title's tracks with the files beside it first: one more file there and the video goes
        from 1 to 2, the sound from 2 to 3. A player that has the title open goes on asking by the old numbers, at
        its next skip or change of quality, and gets another track. (Seen on Jellyfin 12.4. Emby puts files last and
        Plex gives tracks numbers of their own; a file written again under its name moves nothing.)"""
        if item.source != "jellyfin":
            return False
        for v in videos:
            facts, both = self._track_codes(item, v)
            wanted = {facts, both} if self.store.settings.sub_combined else {facts}
            if any(v.with_name(f"{v.stem}.{code}.srt").is_file() != (code in wanted)
                   for code in {*self._all_codes(v), facts, both}):
                return True
        return False

    def being_watched(self, item: PlexItem) -> bool:
        """Whether anyone has this title open in the media server, also paused. False when it doesn't say."""
        until, rows = self._playing.get(item.source, (float("-inf"), []))
        if (began := time.monotonic()) >= until:
            try:
                srv = self.media_server(item.source)
                try:
                    got = srv._get("/Sessions")
                finally:
                    if getattr(srv, "client", None) is not None:
                        srv.client.close()
                rows = [r for r in got if isinstance(r, dict) and isinstance(r.get("NowPlayingItem"), dict)]
            except Exception as e:  # noqa: BLE001 - facts never wait for an answer that doesn't come
                log.info("Couldn't ask %s who is watching: %s", item.app, type(e).__name__)
                rows = []
            ended = time.monotonic()
            took = ended - began  # (a slow one is asked less often: the job waits for each answer)
            self._playing[item.source] = (ended + max(SESSIONS_S, 3 * took if took > self.APP_SLOW_S else 0), rows)
        ours = {canonical_id(item.source, i) for i in (
            item.extra.get("id") or item.rating_key.split("-", 1)[-1],
            *item.extra.get("source_ids", []), *item.extra.get("source_items", []),
            *item.extra.get("part_ids", {}).values())}
        ours.discard("")
        for r in rows:
            now = r["NowPlayingItem"]
            play = r.get("PlayState") if isinstance(r.get("PlayState"), dict) else {}
            if (canonical_id(item.source, now.get("Id")) in ours
                    or canonical_id(item.source, play.get("MediaSourceId")) in ours
                    or now.get("Path") and now["Path"] in item.files):
                return True
        return False

    def tell_apps(self) -> int:
        """Ask the media app again about files it wasn't there to hear of (it was restarting or updating while they were
        written). They showed only after its own next scan, which can be a day away."""
        told, began = 0, time.monotonic()
        for key, item in list(self.items.items()):
            state = self.store.get_state(key)
            if not state.get("tell_app") or state.get("status") in ("queued", "working"):
                continue
            if time.monotonic() - began > self.TELL_S:
                break  # a slow one: the rest at the next look, a minute from now
            if not self.refresh_in_app(item, now=True):
                break  # still not there: no use asking for each title
            message = str(state.get("message") or "").replace(DIDNT_LOOK.format(app=item.app), "")
            self.store.set_state(key, tell_app=None, message=message)
            told += 1
        return told

    def finish_lost(self) -> list[str]:
        """Titles with files of ours beside them and nothing known about them: the power went, or the container was
        killed, within the moments after they were written. They said "Not started" while their facts showed, and
        weren't kept up to date. Looks only at what this server noted down itself, never at a sleeping disk."""
        try:
            noted = {p.name for p in (self.store.root / "sidecars").iterdir()}
        except OSError:
            return []
        queued = []
        for key, item in list(self.items.items()):
            if not noted or not item.track_key or (self.store.get_state(key).get("status") or "new") != "new":
                continue
            paths = [v.with_name(f"{v.stem}.{code}.srt") for v in self._mapped(item) for code in self._track_codes(item, v)]
            if any(self._receipt(p).name in noted for p in paths) and self.enqueue_if_current(item, "community"):
                queued.append(key)
        if queued:
            log.info("Stopped just after writing %d title%s; finishing now", len(queued), "" if len(queued) == 1 else "s")
        return queued

    def after_viewing(self) -> list[str]:
        """Titles whose files waited for someone to finish watching: written now, for those nobody has open."""
        queued = []
        for key, item in list(self.items.items()):
            if self.store.get_state(key).get("after_viewing") and not self.being_watched(item):
                self.store.set_state(key, after_viewing=None)
                if self.enqueue_if_current(item, "community"):
                    queued.append(key)
        return queued

    def _episodes_in(self, video: Path, rating_key: str | None) -> list[tuple[str, PlexItem]]:
        """The episodes whose notes go in this file, in order, when the file holds more than one (Plex lists a double
        episode as two episodes of the same file; for Jellyfin, Emby and media folders the scan does the same). Another
        episode counts once its notes are shown (Ready or Empty); one waiting for review doesn't."""
        item = self.items.get(rating_key) if rating_key else None
        if not item or item.kind != "episode":
            return []
        mine = next((f for f in item.files if (Path(f) if item.source == "files"
                                                else map_path(f, self.store.settings.path_mappings)) == video), None)
        if mine is None:
            return []
        found = []
        for key, other in self.titles_with([mine]):
            if other.kind != "episode" or other.source != item.source or not other.track_key:
                continue
            if key != rating_key and self.store.get_state(key).get("status") not in ("ready", "empty"):
                continue
            found.append((other.season or 0, other.episode or 0, key, other))
        return [(key, other) for _, _, key, other in sorted(found, key=lambda x: (x[0], x[1], x[2]))]

    def write_episodes(self, video: Path, together: list[tuple[str, PlexItem]], bundle: dict, rating_key: str | None,
                       previous: dict | None, cues=None) -> tuple[Path, dict]:
        """One file, several episodes: each episode's notes start after the episodes before it (their reference
        running times) and are then fitted to the file's own dialogue. Without a running time for an episode, the
        episodes after it are left out when there's no dialogue to place them with."""
        if cues is None:
            try:
                cues = self.dialogue(video, rating_key)[0]
            except NoSubtitles:
                cues = []
        notes, mine, at, base = [], None, 0, None
        for key, episode in together:
            if at is None:
                break
            b = bundle if key == rating_key else self.bundle_for(episode.track_key, cues=cues)
            if b:
                track = self.playable(b)
                base = base or track
                moved = dict(track, notes=[_later(n, at) for n in track["notes"]])
                moved.pop("editions", None)
                fitted, stats = sync_track(moved, cues) if cues else (
                    moved, {"notes": len(moved["notes"]), "anchored": 0, "hidden": [], "speed": 1})
                tag = f"s{episode.season or 0:02}e{episode.episode or 0:02}/"
                notes += [dict(n, id=tag + n["id"]) for n in fitted["notes"]]
                if key == rating_key:
                    mine = stats
            runtime = (b or {}).get("reference", {}).get("runtime_ms") if isinstance((b or {}).get("reference"), dict) else None
            at = at + runtime if isinstance(runtime, int) and runtime > 0 else (at if cues else None)
        if mine is None:
            return self.write_sidecar(video, bundle, cues, rating_key=rating_key, previous=previous)
        merged = dict(base, notes=sorted(notes, key=lambda n: (n["start_ms"], n["id"])))
        return self.write_sidecar(video, bundle, cues, rating_key=rating_key, previous=previous, fitted=(merged, mine))

    def read_pictures(self, video: Path, rating_key: str | None, progress=None) -> bool:
        """Learn when the picture subtitles inside a video appear, once: it reads the whole file, so only the queue
        does it. False when the video has none, or is one of several parts (each has a clock of its own)."""
        if len(self.parts_of(video, rating_key)) > 1 or video in unplaced_parts(
                self.local_videos(self.items[rating_key]) if rating_key in self.items else [], self._known_parts(rating_key)):
            return False
        return bool(line_times(video, self.store.root / "picture-times", read=True, progress=progress))

    def _read_other_pictures(self, videos: list[Path], timed: Path, rating_key: str, st) -> None:
        """The title's other copies (a 4K rip beside the 1080p one) may have only picture subtitles."""
        for v in videos:
            if v == timed or v in self.parts_of(timed, rating_key):
                continue
            try:
                self.dialogue(v, rating_key)
            except NoSubtitles:
                self.read_pictures(v, rating_key, lambda m: st(rating_key, message=m))

    def picture_fit(self, track: dict, bundle: dict, video: Path | None, rating_key: str | None,
                    parts: list[Path] | None = None) -> tuple[dict, dict] | None:
        """The track timed by the video's picture subtitles, when their times were read and clearly match. `bundle`:
        the title's whole track, whose facts are all evidence, also those not shown."""
        item = self.items.get(rating_key) if rating_key else None
        if video is None and item is not None:
            video = self.local_video(item)
        if video is None or len(parts or self.parts_of(video, rating_key)) > 1:
            return None
        times = line_times(video, self.store.root / "picture-times")
        if not times:
            return None
        reference = bundle.get("reference")
        runtime = reference.get("runtime_ms") if isinstance(reference, dict) else None
        return fit_pictures(track, bundle.get("notes") or [], times, self._file_length(video),
                            runtime if type(runtime) is int and runtime > 0 else None)

    def fit_for_video(self, track: dict, cues, video: Path | None, rating_key: str | None,
                      *, parts: list[Path] | None = None, bundle: dict | None = None) -> tuple[dict, dict]:
        """Time both playback and subtitle files to this copy. Dialogue takes priority over a cut map, unless it
        says nothing about the timing (another language, another film's subtitles): then the cut map still helps.
        With no dialogue, the times of the copy's picture subtitles come first (`bundle`: see picture_fit)."""
        if cues:
            fitted, stats = sync_track(track, cues)
            if stats["anchored"] or stats.get("timing_matches") or len(cuts(track)) == 1:
                return fitted, stats
            moved, report = self._cut_for_video(track, video, rating_key, parts)
            return (moved, report) if moved["notes"] != track["notes"] else (fitted, stats)
        if by_pictures := self.picture_fit(track, bundle or track, video, rating_key, parts):
            return by_pictures
        was = self.store.get_state(rating_key).get("sync") if rating_key else None
        if isinstance(was, dict) and was.get("pictures") and len(cuts(track)) == 1:
            # Placed by its pictures before, and no longer: never fall back to times nothing vouches for
            hidden = [n["id"] for n in track["notes"]]
            return dict(track, notes=[]), {"notes": 0, "anchored": 0, "hidden": hidden, "speed": 1, "pictures": True}
        if len(cuts(track)) == 1:  # no alternate timeline, so never open a video to measure it
            return track, {"notes": len(track["notes"]), "anchored": 0, "hidden": [], "speed": 1}
        return self._cut_for_video(track, video, rating_key, parts)

    def _cut_for_video(self, track: dict, video: Path | None, rating_key: str | None,
                       parts: list[Path] | None) -> tuple[dict, dict]:
        """The track moved to the cut this copy is, by its name or else its running time (SPEC 6.7)."""
        item = self.items.get(rating_key) if rating_key else None
        if video is None and item is not None:
            video = self.local_video(item)
        edition = edition_name(video) if video else None
        if item and not edition:
            edition = item.extra.get("edition")
        if video is None or pick_cut(track, edition) is not None:
            return to_cut(track, edition)

        # SPEC 6.7 needs the whole movie's runtime. Neither a missing file nor an estimated
        # part boundary (last cue or one millisecond) can identify a shorter edition.
        parts = parts or self.parts_of(video, rating_key)
        if item:
            known = self._known_parts(rating_key)
            versions = item.extra.get("plex_versions")
            if item.source == "plex" and isinstance(versions, list):
                for files in versions:
                    if isinstance(files, list) and len(files) > 1 and all(isinstance(f, str) for f in files):
                        known.append([map_path(f, self.store.settings.path_mappings) for f in files])
            for group in known + stacked(self._mapped(item), known):
                if video in group and group != parts:
                    return to_cut(track, edition)
        lengths = self.part_lengths(parts, rating_key)
        return to_cut(track, edition, sum(lengths) if lengths else None)

    def write_parts(self, parts: list[Path], bundle: dict, rating_key: str | None,
                    previous: dict | None, borrowed=None) -> tuple[Path, dict] | None:
        """A film in several files: fit the notes once to the whole film (the parts' dialogue end to end), then give
        each part the notes that fall in it, on its own clock. When a part before the last can't be measured, the
        parts after it can't be placed: they get no notes rather than the first part's. `borrowed`: gives the dialogue
        of another copy as long as this one, for parts that have none; without any they get no files (None)."""
        own = []
        for part in parts:
            try:
                own.append(self.file_dialogue(part, rating_key)[0])
            except NoSubtitles:
                own.append([])
        lengths = self.part_lengths(parts, rating_key, own)
        lines = [] if borrowed is None or any(own) or lengths is None else borrowed(parts[0], sum(lengths))
        if borrowed is not None and not any(own) and not lines:
            for part in parts:
                self._clear_untimed(part)
            return None
        track = self.playable(bundle)
        if lengths is None:
            log.warning("%s: can't measure every part, so only the first part gets notes", parts[0].name)
            fit = self.fit_for_video(track, own[0], parts[0], rating_key, parts=parts)
            done = self.write_sidecar(parts[0], bundle, own[0], rating_key=rating_key, previous=previous, fitted=fit)
            empty = (dict(track, notes=[]), {"notes": 0, "anchored": 0, "hidden": [], "speed": 1})
            for part, cues in zip(parts[1:], own[1:]):
                self.write_sidecar(part, bundle, cues, rating_key=rating_key, previous=previous, fitted=empty)
            return done
        whole = lines or join_parts(own, lengths)
        fitted, stats = self.fit_for_video(track, whole, parts[0], rating_key, parts=parts)
        first, at, written = None, 0, set()
        for i, (part, length, cues) in enumerate(zip(parts, lengths, own)):
            last = i == len(parts) - 1
            mine = [n for n in fitted["notes"] if at <= n["start_ms"] and (last or n["start_ms"] < at + length)]
            written |= {n["id"] for n in mine}
            piece = dict(fitted, notes=[dict(n, start_ms=n["start_ms"] - at) for n in mine])
            done = self.write_sidecar(part, bundle, cues, rating_key=rating_key, previous=previous,
                                      fitted=(piece, stats))
            first = first or done
            at += length
        # The count is what the files hold: a note placed before the film starts isn't in any part
        left_out = [n["id"] for n in fitted["notes"] if n["id"] not in written]
        return first[0], dict(stats, notes=len(written), hidden=list(stats.get("hidden") or []) + left_out)

    def write_sidecar(self, video: Path, bundle: dict, cues=None, rating_key: str | None = None,
                      previous: dict | None = None, fitted: tuple[dict, dict] | None = None) -> tuple[Path, dict]:
        """Pick the notes for the chosen level, fit them to this copy using its dialogue, then write the
        trivia .srt (and the dialogue + trivia .srt) next to the video. `fitted`: (track, stats) already fitted."""
        s = self.store.settings
        if cues is None:
            try:
                cues = self.dialogue(video, rating_key)[0]
            except NoSubtitles:
                cues = []
        fitted, stats = fitted or self.fit_for_video(self.playable(bundle), cues, video, rating_key, bundle=bundle)
        # Of the facts shown, how many the AI wrote and nobody checked: the Library's badge counts these. It counted
        # every fact the title has, so a title showing 13 facts said "17 AI, not checked".
        stats = {**stats, "unchecked": sum(1 for n in fitted.get("notes") or [] if isinstance(n, dict) and unchecked(n))}
        facts_code, both_code = self._track_codes(self.items.get(rating_key) if rating_key else None, video)
        if (facts_code, both_code) != (s.sub_lang, s.sub_combined_lang) and not s.sub_names_used:
            self.store.update_settings(sub_names_used=True)  # so these files are found again after a switch to Plex
        dest = video.with_name(f"{video.stem}.{facts_code}.srt")
        outputs = {dest: to_srt(fitted, s.sub_prefix)}
        combined = video.with_name(f"{video.stem}.{both_code}.srt")
        if s.sub_combined and cues and combined != dest:
            # The film's own italics stay (narration, songs, voices off screen); the trivia sits under the dialogue
            # (an arrow in a line of dialogue could pass for a timing line in some players' readers)
            dialogue = [(c.start_ms, c.end_ms, ("\n".join(c.styled or c.lines) or c.text).replace("-->", "--\u203a"))
                        for c in cues]
            outputs[combined] = to_combined_srt(fitted, dialogue, s.sub_prefix)
        with self._sidecar_lock:
            first = not self._receipt(dest).exists()
            if previous and any(p.is_file() and not self._noted(p) for p in (dest, combined)):
                old = self.playable(bundle, which=previous["notes_set"], level=previous["notes_level"],
                                    lang=previous["notes_lang"], categories=previous["notes_categories"],
                                    spoilers=previous["notes_spoilers"])
                lengths = {n["id"]: n["duration_ms"] for n in old["notes"]}
                old = sync_track(old, cues)[0] if cues else old
                # As 0.4.0 and earlier wrote them: the current way, or the old one (lengths not scaled to the copy's
                # speed, trivia above the dialogue), so files from before receipts are still recognised after updating
                legacy = dict(old, notes=[dict(n, duration_ms=lengths.get(n["id"], n["duration_ms"])) for n in old["notes"]])
                if old["notes"] and previous["sub_lang"] == s.sub_lang:
                    for render in (to_srt(old, previous["sub_prefix"]), legacy_to_srt(legacy, previous["sub_prefix"])):
                        self._adopt_legacy(dest, render)
                if (old["notes"] and combined != dest and cues and previous["sub_combined"]
                        and previous["sub_combined_lang"] == s.sub_combined_lang):
                    old_dialogue = [(c.start_ms, c.end_ms, "\n".join(c.lines) or c.text) for c in cues]
                    for render in (to_combined_srt(old, old_dialogue, previous["sub_prefix"]),
                                   legacy_to_combined_srt(legacy, old_dialogue, previous["sub_prefix"])):
                        self._adopt_legacy(combined, render)
            # The same track under its other name: Jellyfin's and Emby's before 0.7, or a named one after moving to
            # Plex. An earlier install, its settings folder gone, may have used either (see _take_over).
            codes = [c for c in (s.sub_lang, s.sub_combined_lang) if first or s.sub_names_used]
            renamed = {video.with_name(f"{video.stem}.{name}{c}.srt"): c for c in codes
                       for name in ("", f"{FACTS_NAME}.", f"{BOTH_NAME}.") if _name_fits(video, name + c)}
            renamed = {p: c for p, c in renamed.items() if p not in outputs and p != combined and p.is_file()}
            for path, code in renamed.items():
                if first:
                    self._take_over(path, outputs.get(dest if code == s.sub_lang else combined) or "",
                                    bundle, cues, rating_key)
                    if self._noted(path) and not s.sub_names_used and path.name.endswith(f"actrack.{code}.srt"):
                        self.store.update_settings(sub_names_used=True)  # so its page finds one that was edited
                if self._noted(path):
                    self._refuse_to_replace(path)  # edited by hand: it stays, and no second track beside it
            if first and combined not in outputs:
                self._take_over(combined, "", bundle, cues, rating_key)  # (removed below: that track is switched off now)
            if not fitted.get("notes"):
                outputs = {p: text for p, text in outputs.items() if not self._says_the_same(p, text)}
            for path in outputs:
                self._take_over(path, outputs[path], bundle, cues, rating_key)
                self._refuse_to_replace(path)
            self._receipt(dest).parent.mkdir(exist_ok=True)
            for path, content in outputs.items():
                digest = hashlib.sha256(content.encode()).hexdigest()
                times = 2 if not fitted.get("notes") else 1 if s.sub_prefix.strip() == OWN_SIGN else 3  # (see _shows_a_fact)
                record = "\n".join([digest] * times)
                if path.is_file():
                    self._refuse_to_replace(path)
                    old_digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    receipt = self._receipt(path)
                    if old_digest == digest and self._committed_digest(receipt) == digest.encode():
                        if receipt.read_text() != record:
                            self._write_receipt(path, record)
                        continue  # an upgrade needn't touch unchanged subtitles on a network share
                    # Either is ours meanwhile. Each step is on the disk before the next: after a power cut the file
                    # would match neither, and count as edited by hand for good.
                    self._write_receipt(path, f"{old_digest}\n{digest}")
                    write_replacing(path, content, durable=True)
                    self._write_receipt(path, record)
                else:
                    # The record first: without one, a file whose record then can't be written (a full disk) or never
                    # was (the power went) would be refused as someone else's for good.
                    receipt = self._receipt(path)
                    was = receipt.read_text() if receipt.is_file() else None
                    if was and not video.exists():  # Radarr is renaming it: the record is how the old files are known
                        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(video))
                    self._write_receipt(path, record)
                    try:
                        # (new: dialogue that appeared under this name after the look above is never written over)
                        write_replacing(path, content, durable=True, new=True)
                    except OSError:
                        try:  # (its folder may have been renamed this moment: the record still vouches for the file in it)
                            self._change_receipt(receipt, was)
                        except OSError as e:
                            log.warning("Couldn't put back the record of %s: %s", path.name, e)
                        raise
            if previous:  # the track's code changed (Settings > Display): the files under the old code are ours, stale
                for code in self._old_codes(previous) - {s.sub_lang, s.sub_combined_lang}:
                    if self._owned(stale := video.with_name(f"{video.stem}.{code}.srt")):
                        self._remove_own(stale)
            if combined not in outputs and self._owned(combined):
                self._remove_own(combined)
            for path in renamed:
                if self._owned(path):
                    self._remove_own(path)
            self._clear_renamed(video)
        return dest, stats

    def _renamed_beside(self, video: Path) -> list[Path]:
        """Files of Factrack's beside a video under the names Radarr and Sonarr give them when they rename it. They
        leave out a language code they don't know: Film.zxx.srt becomes Film.1.srt, Film.Factrack.zxx.srt becomes
        Film.Factrack.srt. (Any other name is one its owner chose: a copy of ours as Film.en.srt, for a player.)"""
        try:
            return [p for name in os.listdir(video.parent) if name.startswith(video.stem)
                    and _RENAMED.fullmatch(name, len(video.stem)) and self._owned(p := video.parent / name)]
        except OSError:
            return []

    def _clear_renamed(self, video: Path) -> None:
        """Factrack writes its files under the video's new name, and players listed the renamed ones too, as unknown
        subtitles, for good. Files that were being written when the power went go too."""
        for p in self._renamed_beside(video):
            try:
                self._remove_own(p)
                log.info("Removed %s: a file of Factrack's that was renamed with its video", p.name)
            except OSError as e:
                log.warning("Couldn't remove %s: %s", p, e)
        try:
            names = os.listdir(video.parent)
        except OSError:
            return
        for name in names:
            if name.startswith(".factrack-") and UNFINISHED.fullmatch(name):
                remove_if_old(video.parent / name)

    def settings_changed(self, previous: dict) -> int:
        """After a setting that decides what titles show was saved: every title's files are written again, and when
        a community was switched on or added, or this server's own facts count again, the titles that had nothing to
        show are looked at again now (never the AI). They said "No facts to show yet" until the next scheduled check."""
        # Kept on disk until every title is written: a restart while a big library was being rewritten, or a change
        # saved in the first moments after a start (no titles loaded yet), left the files as they were for good,
        # under the old language code or with the old Amount.
        previous = self._display_pending(previous)
        if not self.index_loaded:
            return 0  # written once the library is read (_resume_display_change)
        with self._display_lock:
            waiting: set = set()
            done = self.rerender_all(previous, waiting)
            if not waiting:  # else: tried again after the next scan (a community didn't answer, a share not mounted)
                self._display_done()
        s = self.store.settings
        if any(k in previous and previous[k] != getattr(s, k) for k in ("community_enabled", "community_url",
                                                                         "community_extra", "notes_source")):
            shared, own = s.notes_source != "server" and self.community_sources(), s.notes_source != "community"
            for key, item in list(self.items.items()):
                if (item.track_key and self.store.get_state(key).get("status") == "missing" and (
                        shared and self.may_have_community_notes(item.track_key)
                        # (facts written here came back only with Get facts, for a title the community doesn't have)
                        or own and (self.store.load_track(item.track_key) or {}).get("notes"))):
                    self.enqueue(key, "community")
        return done

    def show_restored(self, previous: dict) -> None:
        """After a backup was put back (`previous`: the settings until then): what plays beside the videos is again what
        the pages say. A fact hidden or corrected since stayed that way in the player for good, and a title that got its
        facts since went on showing them while its page said it had none."""
        self.settings_changed(previous)  # (noted on disk; done once the library is read, also when that is later)
        self.scan()
        for key, item in list(self.items.items()):
            if (item.track_key and self.store.get_state(key).get("status") not in ("ready", "empty", "review", "queued", "working")
                    and self.own_sidecars(item)):
                self.enqueue(key, "community")

    def _display_file(self) -> Path:
        return self.store.root / "display-change.pending"

    def _display_pending(self, previous: dict) -> dict:
        """Note the settings the files on disk were written with, unless an unfinished change already did (its
        settings are the ones the files still have). Codes used since are remembered too."""
        path = self._display_file()
        try:
            kept = json.loads(path.read_text(encoding="utf-8"))
            kept = kept if isinstance(kept, dict) else None
        except (OSError, ValueError):
            kept = None
        if kept:
            codes = set(kept.get("old_codes") or []) | {previous.get("sub_lang"), previous.get("sub_combined_lang")}
            # (as dict(previous, **kept, old_codes=...) this failed on the third change in a row: `kept` holds
            # old_codes from the second, and the change waited for the next scan)
            previous = {**previous, **kept, "old_codes": sorted(c for c in codes if isinstance(c, str))}
        try:
            self.store._write_json(path, previous, private=True)  # (a collection's address can hold a password)
        except (OSError, TypeError, ValueError) as e:
            log.warning("Couldn't note the display change: %s", e)
        return previous

    def _display_done(self) -> None:
        try:
            self._display_file().unlink(missing_ok=True)
        except OSError:
            pass

    def _resume_display_change(self) -> None:
        """After a scan: finish a display change that a restart cut short, or that was saved before the library
        was read."""
        path = self._display_file()
        if not path.exists() or self._display_resuming:
            return
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if not isinstance(previous, dict) or any(k not in previous for k in (
                "notes_set", "notes_level", "notes_lang", "notes_categories", "notes_spoilers", "sub_prefix",
                "sub_lang", "sub_combined", "sub_combined_lang")):
            self._display_done()
            return
        self._display_resuming = True

        def run():
            try:
                with self._display_lock:
                    if path.exists():
                        waiting: set = set()
                        n = self.rerender_all(previous, waiting)
                        if not waiting:
                            self._display_done()
                        if n:
                            log.info("Finished the display change from before: %d title%s written again", n,
                                     "" if n == 1 else "s")
            except Exception:  # noqa: BLE001 - tried again after the next scan
                log.error("Finishing the display change failed: %s", traceback.format_exc())
            finally:
                self._display_resuming = False
        self._display_thread = threading.Thread(target=run, daemon=True)
        self._display_thread.start()

    @staticmethod
    def _old_codes(previous: dict | None) -> set:
        previous = previous or {}
        return ({previous.get("sub_lang"), previous.get("sub_combined_lang")} | set(previous.get("old_codes") or [])) - {None}

    def rerender_all(self, previous: dict | None = None, deferred: set | None = None) -> int:
        """Rewrite every title's subtitle files after a display setting changed. No AI, no network.
        `deferred` collects the titles that couldn't be looked at just now (see _rerender)."""
        done = 0
        if previous is None:
            previous = vars(self.store.settings).copy()
        # The title being worked on now was rendered with the settings as they were: the worker renders it again
        # once it's done (see _run). Without this it kept the old Amount while its status named the new one.
        self._display_change = (self._display_change[0] + 1, previous)
        # A display update also writes subtitles. Keep its mappings in place for the
        # whole pass, without holding the lock during file I/O or blocking the queue.
        with self._media_lock:
            self._rendering += 1
        try:
            for key, item in list(self.items.items()):
                done += (self._rerender(key, item, previous) if deferred is None
                         else self._rerender(key, item, previous, deferred))
                # (after the title's files are written under the new code, so it is never without any)
                if (self.store.get_state(key).get("status") not in ("queued", "working")
                        and self._retire_old_files(item, previous)):
                    self.refresh_in_app(item)
            return done
        finally:
            with self._media_lock:
                self._rendering -= 1

    def _rerender(self, key: str, item: PlexItem, previous: dict, deferred: set | None = None) -> int:
        """One title's subtitle files written again with the display settings as they are now. 1 if written.
        `deferred`: gets the key of a title left alone only because it couldn't be looked at just now (its video
        isn't visible, or a note repository didn't answer), for the caller to try again later."""
        state = self.store.get_state(key)
        # Retry an existing-file conflict only when the user changed the output paths.
        # A routine refresh must never publish a review draft or retry unrelated failures.
        changed = any(k in previous and previous[k] != getattr(self.store.settings, k)
                      for k in ("sub_lang", "sub_combined_lang", "sub_combined"))
        retry = (state.get("status") == "error" and changed
                 and self._SUBTITLE_CONFLICT in (state.get("message") or "")
                 and state.get("track_key") in (None, item.track_key))
        if not item.track_key or (state.get("status") not in ("ready", "empty") and not retry):
            return 0
        began = self._forgotten
        try:
            videos = self.local_videos(item)
            if not videos:
                if deferred is not None:
                    deferred.add(key)
                return 0
            # A cold start may have the local layer but no community cache yet. Never
            # replace a published mix with only its local notes during an outage.
            if (self.store.settings.notes_source != "server"
                    and (state.get("community_ids") or state.get("community_print") or state.get("origin") == "community")
                    and not self.community_answered(item.track_key)):
                log.warning("%s: keeping existing subtitles until the community is available", key)
                if deferred is not None:
                    deferred.add(key)
                return 0
            stamp, look = self._stamp_read(key, item), self._look()
            timed, bundle, cues = self._timed_copy(key, item, videos)
            if not bundle:
                # Nothing left to show under the settings as they are now (the community switched off, or Where
                # facts come from set to this server only): the status said "Showing 12 facts, from the
                # community" for good, and the files went on showing them.
                self.store.set_state(key, **self._no_facts(
                    key, item, self._own_not_shown(item.track_key) or "No facts to show yet."))
                return 0
            if timed is None:
                self._keep_as_written(key, item, videos[0])
                return 0
            s = self.store.settings
            codes = self._old_codes(previous) | {*self._track_codes(item), s.sub_lang, s.sub_combined_lang} - {None}
            files = [v.with_name(f"{v.stem}.{code}.srt") for v in videos for code in codes if _name_fits(v, code)]
            had = {p for p in files if p.is_file()}
            srt, stats = self.write_sidecars(videos, bundle, key, previous, cues=cues, cue_video=timed)
            # A file added or taken away (a new code, the dialogue + trivia track switched on, a part's first file)
            # shows in the media app only once it looks at the folder again. A file rewritten in place needs nothing.
            if {p for p in files if p.is_file()} != had and not self.refresh_in_app(item):
                self.store.set_state(key, tell_app=True)
        except BeingWatched:
            self.store.set_state(key, after_viewing=True)
            return 0
        except HandEdited as exc:  # ("Subtitle update failed" read like a fault for a file left alone on purpose)
            self.store.set_state(key, message=str(exc), look=look, wrote=self._written(item))
            log.info("%s: %s", key, exc)
            return 0
        except Exception as exc:  # one bad title shouldn't stop the rest
            if self._folder_went(key, exc, item):
                return 0
            message = str(exc) if isinstance(exc, FileExistsError) else "Check subtitle files and storage permissions."
            message = disk_trouble(exc) or message  # the same sentence Get facts gives
            blocked = trouble_folder(exc)
            self.store.set_state(key, status="error", blocked=str(blocked) if blocked else None,
                                 message="Subtitle update failed. Existing subtitles may be outdated. " + message)
            if disk_trouble(exc):  # a full or read-only disk fails for every title: one line each, not a traceback
                log.error("re-rendering %s failed: %s", key, disk_trouble(exc))
            else:
                log.error("re-rendering %s failed: %s", key, traceback.format_exc())
            return 0
        s = self.store.settings
        if not self._read_whole(item.track_key, began):
            self.store.set_state(key, community_print="?")  # (the next check writes them again)
            if deferred is not None:
                deferred.add(key)
        shown, total = stats["notes"], len(bundle.get("notes", []))
        # The same status line as Send to Plex: where the notes came from and what this copy leaves out stay.
        self.store.set_state(key, status="ready" if shown else "empty", notes=shown, available=total, sync=stats,
                             sidecar=str(srt), unchecked=stats.get("unchecked", count_unchecked(bundle)), track_key=item.track_key, files=list(item.files),
                             stamp=stamp, copies=self._copies(item, stats), look=look, wrote=self._written(item),
                             message=showing(shown, total, s.notes_level, self.store.get_state(key).get("origin"),
                                             len(stats.get("hidden") or []))
                             + (self._says_untimed(stats) if shown else self._none_chosen(bundle)))
        return 1

    def _web_pages(self, item: PlexItem, wiki, model, st) -> list:
        """With "Research on the web too" on: up to 5 pages about the title besides Wikipedia (web_sources)."""
        if not self.store.settings.research_web:
            return []
        st(message="Reading articles about it on the web", progress=0.15)
        what = (f'the TV episode "{item.title}" of {item.show_title}' if item.kind == "episode"
                else f'the film "{item.title}"' + (f" ({item.year})" if item.year else ""))
        with self._web_client() as http:
            web = web_sources.gather(http, wiki, what, llm=model, check_address=self.web_address_ok)
        log.info("%s: read %d web page%s besides Wikipedia: %s", item.label, len(web), "" if len(web) == 1 else "s",
                 ", ".join(p.name for p in web) or "none usable")
        return web

    def _web_client(self) -> httpx.Client:
        """For pages anywhere on the web: no redirects followed by httpx (web_sources checks every hop)."""
        from .sources import USER_AGENT
        # Without a test's fake web, connect only to addresses checked as they're connected to (no DNS rebinding).
        return httpx.Client(transport=self.web_transport or web_sources.pinned_transport(), trust_env=False,
                            headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=False)

    def _http_client(self) -> httpx.Client:
        from .sources import USER_AGENT
        return httpx.Client(transport=self.http_transport, headers={"User-Agent": USER_AGENT}, timeout=30,
                            follow_redirects=True)

    # ---- Queue ----
    def enqueue_if_current(self, item: PlexItem, trigger: str) -> bool:
        """A scan or connection switch during a slow lookup can give the same key to another title."""
        with self._scan_lock:
            if self.items.get(item.rating_key) is not item:
                return False
            self.enqueue(item.rating_key, trigger)
            return True

    def enqueue(self, rating_key: str, trigger: str = "manual", from_ms: int | None = None) -> None:
        """trigger: manual (one title, by you), regenerate (new AI notes on purpose), bulk (Get notes for every title),
        new, nightly, play, or app (an app asked, for someone about to watch it from from_ms: it goes first)."""
        revision = self.connection_revision
        with self._media_lock:
            if revision == self.connection_revision:
                self._enqueue(rating_key, trigger, from_ms)

    def _enqueue(self, rating_key: str, trigger: str, from_ms: int | None) -> None:
        rank = {"regenerate": 3, "manual": 2, "fill-manual": 1, "more-manual": 1}
        waiting = self._triggers.get(rating_key)
        if trigger in ("app", "app-fill", "app-more") and from_ms is not None:
            self._from_ms[rating_key] = max(0, int(from_ms))
        if waiting is not None:  # already in the queue: keep one place, with the stronger reason
            if rank.get(trigger, 0) > rank.get(waiting, 0) or (trigger == "app" and waiting not in rank):
                self._triggers[rating_key] = trigger
            if trigger in ("app", "app-fill", "app-more"):
                self.queue.put_front(rating_key)
            return
        self._triggers[rating_key] = trigger
        was = self.store.get_state(rating_key)
        before = was.get("status") or "new"
        if before in ("queued", "working"):
            before = was.get("before") or "new"
        # `before`: what the title showed until now, for a restart to go back to (see __init__)
        retry = {}
        if before in ("no-subs", "error") and was.get("status") == before:
            retry["retry_message"] = was.get("message")
        self._place += 1
        self.store.set_state(rating_key, status="queued", message="Waiting", progress=0, live=None, before=before,
                             queued_by=trigger, place=self._place, **retry)
        if trigger in ("app", "app-fill", "app-more"):
            self.queue.put_front(rating_key)
        else:
            self.queue.put(rating_key)
        self._ensure_worker()

    def ai_waiting(self) -> int:
        """How many titles in the queue may use the AI once it's their turn."""
        s = self.store.settings
        if s.ai_provider == "none" or s.notes_source == "community":
            return 0
        return sum(t in ASKS_AI for t in list(self._triggers.values()))

    def stop_ai(self) -> int:
        """The titles still waiting get what the community has, without the AI. One an app asked for goes on: someone is
        about to watch it. Returns how many were changed; the title being worked on now is finished first."""
        with self._media_lock:
            keys = [k for k, t in self._triggers.items() if t in ASKS_AI]
            for key in keys:
                known = self.store.get_state(key).get("before") in ("ready", "empty", "review")
                self._triggers[key] = trigger = "community" if known else "bulk-community"
                self.store.set_state(key, queued_by=trigger)  # (a restart goes on the same way)
            self._ai_stops += 1
        return len(keys)

    def _ensure_worker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._worker = threading.Thread(target=self._run, daemon=True, name="factrack-worker")
        self._worker.start()

    READ_AHEAD, LOOK_AHEAD = 4, 100  # titles read at once, out of this many next in the queue

    def _read_ahead(self, key: str) -> None:
        """In a long job most of each title's time went on waiting for its facts to come from the community. Those of
        the next few titles are read while this one is worked on; the queue itself still goes one title at a time."""
        track = self.items[key].track_key
        mine = self._ahead.pop(track, None)
        for k in [k for k, t in self._ahead.items() if not t.is_alive()]:
            del self._ahead[k]
        listed = [] if self.store.settings.notes_source == "server" else [
            (url, hit[1]) for _, url in self.community_sources() if (hit := self._index.get(url)) and hit[1]]
        if self._ahead_none:  # nothing to read in the titles ahead, a moment ago
            self._ahead_none -= 1
            listed = []
        ahead = self.queue.next(self.LOOK_AHEAD) if listed else ()
        for k in ahead:
            if len(self._ahead) >= self.READ_AHEAD:
                break
            item = self.items.get(k)
            t = item and item.track_key
            if not t or t == track or t in self._ahead or self._triggers.get(k) in (None, "manual", "regenerate", "community"):
                continue  # (a pressed button reads its title's facts afresh)
            if any(t in paths and (url, t) not in self._community for url, paths in listed):
                self._ahead[t] = threading.Thread(target=self._read_one_ahead, args=(t,), daemon=True, name="read-ahead")
                self._ahead[t].start()
        else:
            if len(ahead) == self.LOOK_AHEAD and not self._ahead:  # (with fewer, others may still be on their way in)
                self._ahead_none = self.LOOK_AHEAD // 2
        if mine:
            mine.join(40)  # (not asked for a second time)

    def _read_one_ahead(self, track_key: str) -> None:
        try:
            self.community_bundles(track_key)
        except Exception:  # noqa: BLE001 - its own turn asks again, and says what is wrong
            log.debug("Reading %s ahead failed", track_key, exc_info=True)

    def _run(self) -> None:
        worked = False
        while True:
            if worked and self.queue.empty():
                worked = False
                if self._nothing_yet:
                    log.info("Titles looked at that have no facts yet: %d", self._nothing_yet)
                    self._nothing_yet = 0
                _give_back_memory()
            key = self.queue.get()
            self.current, worked = key, True
            trigger = before = None
            changes, stops = self._display_change[0], self._ai_stops
            try:
                with self._media_lock:  # (never between a look at what waits and a change to it: it waited for good)
                    trigger = self._triggers.pop(key, None)
                before = self.store.get_state(key).get("before")
                if trigger is None:  # a stale entry: never treat it as a press of the button (no AI limits)
                    continue
                if key not in self.items:
                    self._left_library(key)
                    continue
                self._stamps[key] = self.copy_stamp(self.items[key])
                self._read_ahead(key)
                if trigger in ("manual", "regenerate"):  # you pressed a button: look at the community afresh
                    item = self.items.get(key)
                    if item and item.track_key:
                        self.forget_community(item.track_key)
                if trigger == "community":  # Check community: only the community's notes, never the AI
                    self.check_community(key)
                elif trigger == "bulk-community":
                    # Honor a no-usage preview even if limits reset or a provider is enabled while queued.
                    # Use the usual subtitle and local track checks, without a follow-up Maximalist fill.
                    self.process(key, trigger="community")
                elif trigger == "regenerate":  # Regenerate: new AI notes even when the community has some
                    self.process(key, force_generate=True, trigger="manual")
                elif trigger in FILL_TRIGGERS or trigger in MORE_TRIGGERS:
                    self.fill(key, trigger=trigger)
                else:
                    self.process(key, trigger=trigger)
                    if self._ai_stops == stops:
                        self._maybe_fill(key)
                if self._display_change[0] != changes and key in self.items:  # a display setting changed meanwhile
                    self._rerender(key, self.items[key], self._display_change[1] or vars(self.store.settings).copy())
                if key in self.items:
                    # A language code changed while this title waited its turn: the change passed it by (it was
                    # busy), and a title that ends without files (no subtitles) kept its old ones under the old code.
                    self._retire_old_files(self.items[key])
                    if self.store.get_state(key).get("status") == "no-subs":
                        # What was beside the video when no subtitles were found: the scheduled check looks again
                        # only once that changes (see scheduled_no_subs_same).
                        # (not while subtitles that couldn't be read are still worth another try)
                        again = 0 < (self.store.get_state(key).get("unread") or 0) < self.UNREAD_TRIES
                        self.store.set_state(key, nosubs_stamp=None if again else self._no_subs_stamp(self.items[key]))
                    state = self.store.get_state(key)
                    changing = state.get("status") in ("ready", "empty") and self._still_changing(key, self.items[key])
                    if changing != bool(state.get("changing")):
                        self.store.set_state(key, changing=changing or None)  # look_again looks at it again soon
            except Exception as e:  # keep the worker alive, show the error on the item
                if key not in self.items:
                    self._left_library(key)
                    continue
                if self._folder_went(key, e):
                    continue
                trouble, blocked = disk_trouble(e), trouble_folder(e)
                log.error("processing %s failed: %s", key, trouble or traceback.format_exc())
                plain = isinstance(e, (RuntimeError, httpx.HTTPError, OSError)) and str(e)
                self.store.set_state(key, status="error", blocked=str(blocked) if blocked else None,
                                     message=trouble or str(e)[:300] if trouble or plain else
                                     f"Something went wrong ({type(e).__name__}: {str(e)[:200]}). Press Get facts to try "
                                     "again. If it keeps happening, Settings › Download diagnostics and send the file.")
            finally:
                try:
                    item = self.items.get(key)
                    if item and trigger is not None:
                        st = self.store.get_state(key)
                        if trigger in ("manual", "regenerate", "fill-manual", "more-manual"):
                            # The page answers a button press. Forget superseded automatic alerts too.
                            if before != st.get("status"):
                                self.notifier.forget(item.label, key)
                        else:
                            self.notifier.title(item.label, before, st.get("status"), str(st.get("message") or ""), key)
                except Exception:  # noqa: BLE001 - a notification never stops the titles after this one
                    log.exception("Noting %s for a notification failed", key)
                self._stamps.pop(key, None)
                self.current = None
                self.queue.task_done()

    def _beside_video(self, key: str, path) -> bool:
        """Whether a path is in one of the folders the title's videos are (or just were) in."""
        try:
            return bool(path) and Path(str(path)).parent in {v.parent for v in self._mapped(self.items[key])}
        except (KeyError, OSError, ValueError):
            return False

    def _folder_went(self, key: str, exc: Exception, item: PlexItem | None = None) -> bool:
        """A title's folder was deleted or renamed while its files were being written: no fault of the server's, so
        one line and no traceback. The next look at the library finds where it went. True when that is what failed."""
        if not isinstance(exc, FileNotFoundError) or not exc.filename:
            return False
        if item is not None and not self._beside_video(key, exc.filename):
            try:  # written for where its videos were when this began; the library has been read since
                if Path(str(exc.filename)).parent in {v.parent for v in self._mapped(item)}:
                    log.info("%s: its folder changed while its facts were written; the scan writes them again",
                             item.label)
                    return True
            except (OSError, ValueError):
                pass
            return False
        if not self._beside_video(key, exc.filename):
            return False
        log.warning("%s: its video's folder went away while its facts were written", self.items[key].label)
        self.store.set_state(key, status="error", message="This title's folder was moved or deleted while its facts "
                             "were being written. Scan the library, then press Get facts.")
        return True

    def _left_library(self, key: str) -> None:
        """A title that left the library while it waited its turn (its video renamed or deleted, or removed from
        the media app, and a scan since): there is nothing to work on. It logged a Python traceback and was marked
        as an error. What it showed before stays, so a video that only changed its name is known again."""
        st = self.store.get_state(key)
        if st.get("status") in ("queued", "working"):
            before = st.get("before") or "new"
            self.store.set_state(key, status=before, live=None, progress=1, message=st.get("retry_message") or (
                "Its video left the library before its facts were looked at."))
        log.info("%s is no longer in the library; skipped", key)
        self._follow_rename(key)

    def _follow_rename(self, key: str) -> None:
        """A video renamed just as its title waited its turn or was being written: the scan saw a title never seen
        (the old one was busy, so nothing was handed over) and it had no facts until the next scheduled check. Now
        that the old one is let go, what was known of it goes to the new name and its facts are written (never the
        AI), by the same rule as _adopt_renamed: the same match, the old video gone, the new one in the same folder
        or under the same file name, and only one such title."""
        st = self.store.get_state(key)
        if not key.startswith("file-") or key in self.items or not isinstance(st.get("files"), list) or not (
                st.get("status") in ("ready", "empty") or st.get("sidecar")):
            return
        part = lambda k: k[len("file-"):].partition("-e")[2]  # noqa: E731
        before = [Path(f) for f in st["files"] if isinstance(f, str)]
        if not before or any(os.path.lexists(f) for f in before):
            return
        news = [k for k, it in list(self.items.items())
                if k.startswith("file-") and it.track_key == st.get("track_key") and part(k) == part(key)
                and (self.store.get_state(k).get("status") or "new") == "new" and not self.store.get_state(k).get("sidecar")
                and k not in self._triggers and self.current != k
                and any(a.parent == Path(b).parent or a.name == Path(b).name for a in before for b in it.files)]
        if len(news) != 1:
            return
        self.store.move_state(key, news[0])
        self._files_changed(news[0], self.items[news[0]], st["files"])

    # ---- Maximalist: fill the empty stretches ----
    def gaps_for(self, track_key: str, cues=None) -> list[tuple[int, int]]:
        """Stretches of this title's dialogue with no note for longer than fill_every_s, on this copy's times."""
        cues = cues if cues is not None else self.dialogue_for(track_key)
        bundle = self.bundle_for(track_key, None, cues) if cues else None
        if not bundle:
            return []
        starts = [n["start_ms"] for n in bundle.get("notes") or [] if isinstance(n.get("start_ms"), int)]
        return fill_mod.gaps(starts, cues, self.store.settings.fill_every_s * 1000)

    def _maybe_fill(self, rating_key: str) -> None:
        """With the Amount at Maximalist, queue a fill for a title that has notes but empty stretches, once per
        fill_every_s setting (a fill that found nothing more to say isn't retried every night)."""
        s = self.store.settings
        item = self.items.get(rating_key)
        if (s.notes_level != fill_mod.MAXIMALIST or s.notes_source == "community"  # (what it writes wouldn't be shown)
                or not item or not item.track_key):
            return
        if self.store.get_state(rating_key).get("status") not in ("ready", "review"):
            return
        own = self.store.load_track(item.track_key) or {}
        if (own.get("filled") or {}).get("every_s") == s.fill_every_s or self.llm_factory() is None:
            return
        if self.gaps_for(item.track_key):
            self.enqueue(rating_key, "fill")

    def more(self, rating_key: str, trigger: str = "more-manual") -> dict:
        """Find more: for a title that already has notes, have the AI look for facts none of them covers, anywhere
        in the film, and add them without moving or replacing any note. New notes keep clear of the moments the
        existing ones appear, and one that says the same thing as a note the title has is dropped."""
        return self.fill(rating_key, trigger=trigger)

    def fill(self, rating_key: str, trigger: str = "fill-manual") -> dict:
        """Have the AI write notes for the stretches with none, keeping every note the title has. Same sources,
        proof and fact-check as any AI note; counts toward the AI limits like a title. With a Find more trigger
        (MORE_TRIGGERS), the whole film is open: see `more`."""
        finding = trigger in MORE_TRIGGERS
        item = self.items.get(rating_key)
        if item is None:
            raise KeyError(rating_key)
        s = self.store.settings
        st = lambda **f: self.store.set_state(rating_key, **f)  # noqa: E731
        if not item.track_key:
            return st(status="skipped", message=item.unmatched_reason())
        cues, where = None, None
        for v in self.local_videos(item):
            try:
                cues, where = self.dialogue(v, rating_key, lambda m: st(message=m))
                break
            except NoSubtitles:
                continue
        if not cues:
            return st(status="no-subs", message=("Finding more" if finding else "Filling the gaps")
                      + " needs this title's subtitles. Press Get facts first.")
        every = s.fill_every_s * 1000
        spans = [(cues[0].start_ms, max(c.end_ms for c in cues))] if finding else self.gaps_for(item.track_key, cues)
        own = original = self.store.load_track(item.track_key)
        task = "Finding more" if finding else "Filling the gaps"

        def done(note: str = "", origin: str = "saved") -> dict:
            """Show the title as it now is (the queue set it to waiting), plus why nothing more was written."""
            r = self.publish(rating_key, cues=cues, origin=origin, where=where, cue_video=v)
            return st(message=f"{r.get('message', '')}. {note}".strip(". ") + ".") if note else r

        if not spans and not finding:
            if own is not None:
                marked = dict(own, filled={"every_s": s.fill_every_s, "at": int(time.time())})
                if not self.store.replace_if_current(item.track_key, original, marked):
                    return self._newer_notes(rating_key)
            return done(f"No stretch of dialogue goes {s.fill_every_s // 60 or 1}+ minutes without a note")
        model = self.llm_factory()
        if model is None:
            return done(f"{task} needs an AI provider: add one in Settings")
        why_not = self.ai_permission({"fill-manual": "manual", "app-fill": "app", "more-manual": "manual",
                                      "app-more": "app"}.get(trigger, trigger))
        if why_not:
            return done(why_not)
        st(status="working", message="Looking for more facts" if finding else "Looking for empty stretches",
           progress=0.05, started=time.time(), live=None, trigger=trigger)
        model = _Metered(model)
        title = item.show_title if item.kind == "episode" else item.title
        episode_info = {"show": item.show_title or "", "title": item.title, "season": item.season,
                        "show_imdb": item.show_imdb, "imdb": item.imdb} if item.kind == "episode" else None
        st(message="Gathering sources", progress=0.1)
        try:
            with self._http_client() as http:
                wiki = fetch_wikipedia(item.imdb if item.kind == "movie" else None, item.title, client=http,
                                       episode=episode_info)
        except httpx.HTTPError as e:  # (its facts still show: the title ended as an error, with a link nobody can read)
            return done(f"{task} failed: {e}")
        web = self._web_pages(item, wiki, model, st)
        if wiki is None and not web:
            if model.calls:
                self.store.add_usage(time=time.time(), key=rating_key, title=item.label, calls=model.calls,
                                     chars=model.chars, manual=trigger in ("fill-manual", "more-manual"), model=model.model)
            return done("No Wikipedia article found to " + ("find more from" if finding else "fill the gaps from"))
        sources = number_sources(([wiki] if wiki else []) + web)
        # Every note the title has, from any source, even ones hidden or not shown at this amount: none is repeated.
        have = (self.bundle_for(item.track_key, "both", cues) or {}).get("notes") or []
        have += [n for b in self.community_bundles(item.track_key) for n in b.get("notes") or []
                 if isinstance(n, dict) and n.get("id") not in {h.get("id") for h in have}]
        gap_cues = cues if finding else [c for c in cues if any(lo <= c.start_ms < hi for lo, hi in spans)]
        kind = "episode" if item.kind == "episode" else "film"
        if finding:
            part = (f"The {kind} already has the notes listed as already covered. Find different facts the sources "
                    "state that none of those notes mentions, anywhere in the {kind}. If the sources have nothing new, "
                    "write fewer notes or none.").replace("{kind}", kind)
            budget = min(s.max_notes, MORE_NOTES)
        else:
            part = (f"The {kind} already has notes everywhere except these stretches: {fill_mod.describe(spans, clock)}. "
                    "These subtitle cues are only those stretches. Write notes for these cues only, about facts the "
                    "notes listed as already covered don't mention. If the sources have nothing for a stretch, skip it.")
            budget = min(s.max_notes, fill_mod.slots(spans, every))
        own_ids = {n.get("id") for n in (own or {}).get("notes") or []} | {n.get("id") for n in have}
        first = 1 + max([int(i[1:]) for i in own_ids if isinstance(i, str) and re.fullmatch(r"n\d+", i)] or [0])
        st(message=f"Writing facts for {len(spans)} empty stretch{'es' if len(spans) != 1 else ''}", progress=0.2)
        try:
            got, bad = generate_notes(
                model, item.label, gap_cues, sources, max_notes=budget, verify=s.verify_notes,
                min_gap_ms=min(s.min_gap_s * 1000, every), log=lambda m: st(message=m), part=part, first_id=first,
                covered=[str(n.get("text") or "") for n in have if n.get("text")],
                placed_ms=[n["start_ms"] for n in have if isinstance(n.get("start_ms"), int)])
        except Exception as e:
            log.exception("%s: the AI call failed (%s)", item.label, task)
            if model.calls:
                self.store.add_usage(time=time.time(), key=rating_key, title=item.label, calls=model.calls,
                                     chars=model.chars, manual=trigger in ("fill-manual", "more-manual"), model=model.model)
            return done(f"{task} failed: " + llm_mod.explain(e))
        repeats = [n for n in got if any(same_note_fact({"text": n.text, "start_ms": n.start_ms}, h) for h in have)]
        got = [n for n in got if n not in repeats]
        self.store.add_usage(time=time.time(), key=rating_key, title=item.label, calls=model.calls,
                             chars=model.chars, manual=trigger in ("fill-manual", "more-manual"), model=model.model)
        episode = {"season": item.season, "episode": item.episode} if item.kind == "episode" else None
        fresh = build_track(got, cues, item.show_imdb if episode else item.imdb,
                            item.show_tmdb if episode else item.tmdb, title, getattr(model, "model", "unknown"),
                            episode=episode, tvdb=item.show_tvdb if episode else None)
        if own is None:
            own = dict(fresh, notes=[], official=[])
        # New notes go after the title's own ranking: the notes it had stay its best, and keep showing at every amount.
        notes = sorted((own.get("notes") or []) + fresh["notes"], key=lambda n: n["start_ms"])
        own = dict(own, notes=notes, official=list(own.get("official") or []) + [n["id"] for n in fresh["notes"]],
                   generated=own.get("generated") or fresh["generated"],
                   **({} if finding else {"filled": {"every_s": s.fill_every_s, "at": int(time.time())}}))
        if not self.store.replace_if_current(item.track_key, original, own):
            return self._newer_notes(rating_key)
        log.info("%s: %s added %d notes (%d dropped, %d repeats)", item.label, task.lower(), len(got), len(bad),
                 len(repeats))
        where_ = "" if finding else " for the empty stretches"
        if not s.auto_publish and got:
            return st(status="review", progress=1, live=None, origin="generated", finished=time.time(),
                      message=f"{len(got)} new fact{'' if len(got) == 1 else 's'}{where_} {'is' if len(got) == 1 else 'are'} ready to "
                              f"review. Press {send_label(item)}.")
        if not got:
            return done("The sources had nothing new to say" + (" about the empty stretches" if not finding else
                        ". Turn on Research on the web too in Settings to give the AI more to read"
                        if not s.research_web else ""))
        return done(f"Found {len(got)} more" if finding else f"Added {len(got)} for the empty stretches", origin="generated")

    def library_row(self, item: PlexItem) -> dict:
        """Only fields shown on the list. Avoid copying paths and per-version metadata for every title."""
        state = self.store.get_state(item.rating_key)
        return {"rating_key": item.rating_key, "title": item.title, "label": item.label, "kind": item.kind,
                "year": item.year, "show_title": item.show_title, "season": item.season, "episode": item.episode,
                "track_key": item.track_key, "source": item.source, "app": item.app, "lookup": self.lookup_state(item),
                "extra": {"library": item.extra.get("library")}, "poster": posters.version(item),
                "state": {k: state[k] for k in ("status", "notes", "message", "unchecked") if k in state}}

    def subtitle_source(self, item: PlexItem) -> str | None:
        """Where a title's dialogue would come from, without reading it: None when there is none."""
        video = self.local_video(item)
        if video is None:
            return None
        if any(sidecar_candidates(video, ext, skip=self._ours) for ext in ("srt", "ass", "ssa", "vtt")):
            return "file next to the video"
        if embedded_text_streams(video):
            return "inside the video"
        try:
            if item.source == "plex" and plex_subtitle_streams(self.plex().item(item.rating_key)):
                return "downloaded by Plex"
            if item.source in SERVER_KINDS:
                srv = self.media_server(item.source)
                try:
                    if srv.subtitle_streams(srv.item(item.extra.get("id") or "")):
                        return f"downloaded by {item.app}"
                finally:
                    srv.client.close()
        except httpx.HTTPError:
            pass
        return PICTURES_INSIDE if picture_streams(video) else None

    def item_dict(self, item: PlexItem) -> dict:
        d = asdict(item)
        d.update(label=item.label, track_key=item.track_key, state=self.store.get_state(item.rating_key),
                 unmatched=None if item.track_key else item.unmatched_reason(), app=item.app,
                 send_label=send_label(item), matched_by=item.extra.get("by") if item.source == "files" else None,
                 lookup=self.lookup_state(item), poster=posters.version(item))
        return d


class _Metered:
    """Counts what the AI is asked and answers, for the usage panel and limits."""

    def __init__(self, llm):
        self.llm, self.calls, self.chars = llm, 0, 0
        self.model = getattr(llm, "model", "unknown")

    def complete(self, system: str, user: str) -> str:
        reply = self.llm.complete(system, user)
        self.calls += 1
        self.chars += len(system) + len(user) + len(reply or "")
        return reply

    @property
    def find_pages(self):
        """The provider's web search, counted like any other call (None when the provider has none)."""
        finder = getattr(self.llm, "find_pages", None)
        if not callable(finder):
            return None

        def counted(what: str, avoid: tuple[str, ...] = ()) -> list[str]:
            self.calls += 1  # counted when asked: a search that fails halfway was still paid for
            self.chars += len(what)
            urls = finder(what, avoid=avoid) or []
            self.chars += sum(len(u) for u in urls)
            return urls
        return counted


def join_parts(own: list[list], lengths: list[int]) -> list:
    """The dialogue of a film's parts end to end, on the whole film's clock."""
    out, at = [], 0
    for cues, length in zip(own, lengths):
        # numbered again from 1: the AI names lines by number, so a number must mean one line of the whole film
        out += [Cue(len(out) + k + 1, c.start_ms + at, c.end_ms + at, c.text, c.lines, c.styled)
                for k, c in enumerate(cues)]
        at += length
    return out


def _later(note: dict, by: int) -> dict:
    """A note, and the lines it is fitted by, moved later by `by` ms (the next episode in a double-episode file)."""
    out = dict(note, start_ms=note["start_ms"] + by)
    anchor = note.get("anchor")
    if isinstance(anchor, dict):
        anchor = dict(anchor)
        if isinstance(anchor.get("cue_start_ms"), int) and not isinstance(anchor["cue_start_ms"], bool):
            anchor["cue_start_ms"] += by
        if isinstance(anchor.get("near"), list):
            anchor["near"] = [dict(x, cue_start_ms=x["cue_start_ms"] + by)
                              if isinstance(x, dict) and isinstance(x.get("cue_start_ms"), int)
                              and not isinstance(x["cue_start_ms"], bool) else x for x in anchor["near"]]
        out["anchor"] = anchor
    return out


def friendly(name: str) -> str:
    """The default community by the name people know, instead of its GitHub path."""
    return "Factrack community" if name == COMMUNITY_REPO else name


def send_label(item: PlexItem) -> str:
    """The button that writes a title's subtitle files now."""
    return "Update subtitles" if item.source == "files" else f"Send to {item.app}"


def listed_titles(answer: httpx.Response) -> list[dict]:
    """The titles in a collection's index.json. ValueError when the address answers with something else."""
    try:
        index = answer.json()
    except RecursionError as e:
        raise ValueError("not a list of titles") from e
    titles = index.get("titles", []) if isinstance(index, dict) else None
    if not isinstance(titles, list):
        raise ValueError("not a list of titles")
    return [t for t in titles if isinstance(t, dict) and isinstance(t.get("path"), str)]


def no_subs_help(item: PlexItem) -> str:
    if item.source == "plex":
        return ("Plex can download them: open the title in Plex, choose the subtitles menu, then Search, and pick an "
                "English one.")
    if item.source in SERVER_KINDS:
        return (f"{item.app} can download them with its OpenSubtitles plugin: open the title in {item.app}, choose "
                "Edit subtitles (or Search for subtitles), and pick an English one.")
    return ("Put an English .srt file next to the video with the same name (for example Movie.en.srt), or use a video "
            "that has English subtitles inside it.")


def count_unchecked(track: dict | None) -> int:
    """How many of a title's notes the AI wrote and no person has checked yet (SPEC 5), for the Library."""
    return sum(1 for n in (track or {}).get("notes") or [] if isinstance(n, dict) and unchecked(n))


def clock(ms: int) -> str:
    """0:20 style (hours:minutes), for messages a viewer reads."""
    m = max(0, ms) // 60_000
    return f"{m // 60}:{m % 60:02d}"


def live_parts(cues, from_ms: int | None, kind: str = "film") -> list[tuple]:
    """How to write a title: [(cues, what to tell the model, share of the dialogue, (from_ms, to_ms))].
    One part normally. When someone is about to watch from from_ms: the next LIVE_FIRST_MS from there first (a third
    of a shorter title, so episodes get early notes too), then the rest, unless that first stretch is most of it."""
    end = cues[-1].end_ms if cues else 0
    whole = [(cues, "", 1.0, (0, end))]
    if from_ms is None or not cues:
        return whole
    first_ms = min(LIVE_FIRST_MS, max(5 * 60_000, end // 3))  # a half-hour episode: its first third
    start = min(max(0, from_ms), max(0, end - first_ms))
    stop = start + first_ms
    first = [c for c in cues if start <= c.start_ms < stop]
    rest = [c for c in cues if not start <= c.start_ms < stop]
    if not first or not rest or len(rest) < len(cues) // 4:
        return whole
    return [(first, f"These subtitle cues are only {clock(start)} to {clock(stop)} of the {kind}, the part someone is "
                    "about to watch. Write notes for this stretch only.", len(first) / len(cues), (start, stop)),
            (rest, f"These subtitle cues are the rest of the {kind}: notes for {clock(start)} to {clock(stop)} are "
                   "already written. Write notes for these cues only.", len(rest) / len(cues), (0, end))]


def interleave(parts: list[list[str]]) -> list[str]:
    """One best-first ranking from several best-first lists, each spread evenly through it (so a light level
    isn't all from the first part written)."""
    scored = [((i + 0.5) / len(p), k, nid) for k, p in enumerate(parts) for i, nid in enumerate(p)]
    return [nid for _, _, nid in sorted(scored)]


def _cue_dicts(cues) -> list[dict]:
    """Cues from read_srt as the reference library wants them."""
    return [c if isinstance(c, dict) else
            {"start_ms": c.start_ms, "end_ms": c.end_ms, "text": c.text, "lines": list(c.lines) or [c.text]}
            for c in cues or []]


def _gone(at: float) -> float:
    """Seconds since `at`. Less than none is a clock that was set back meanwhile, as on a server that starts with the
    wrong time and gets the right one a minute later: then it counts as long ago, so nothing kept is kept for longer."""
    gone = time.time() - at
    return gone if gone >= 0 else float("inf")


CLOCK_END_MS = 100 * 3_600_000  # a subtitle file's clock stops at 99:59:59
TEXT_END = 5_000  # the spec allows 200 characters: past this it isn't a fact, and one line of 30,000 can stop a player


def is_bundle(bundle) -> bool:
    return isinstance(bundle, dict) and str(bundle.get("format", "")).startswith("factrack-bundle/0.")


def usable_bundle(bundle) -> dict | None:
    """Read a community bundle the way a reader should: tolerantly. Fields this server doesn't know (from a newer
    0.x format) are kept and ignored, and a note that can't be shown is dropped rather than losing the whole
    title. Only something that isn't a Factrack bundle at all is refused."""
    if not is_bundle(bundle):
        return None
    # The same rule as every reference library (client.usable, SPEC 11.1), so this server and an app reading the
    # community's files directly always show the same notes. (It used to also want an anchor, so a note without
    # one played in apps and not here; and `notes` or `official` of the wrong type raised.)
    notes = [n for n in (bundle.get("notes") if isinstance(bundle.get("notes"), list) else []) if fk_usable(n)
             and n["start_ms"] + n["duration_ms"] < CLOCK_END_MS and len(n["text"]) <= TEXT_END]
    if not notes:
        return None
    ids = {n["id"] for n in notes}
    official = bundle.get("official") if isinstance(bundle.get("official"), list) else []
    out = dict(bundle, notes=notes, official=[i for i in official if isinstance(i, str) and i in ids])
    # The rest of a title, in the shapes the spec gives them: a repository anyone may add can publish anything, and
    # one damaged file must never take down the list of every title (it did: /api/v1/tracks answered 500).
    for name, kind in (("ids", dict), ("reference", dict), ("checks", dict), ("episode", dict), ("rejected", list),
                       ("generated", dict)):
        if name in out and not isinstance(out[name], kind):
            del out[name]
    ep = out.get("episode")
    if ep is not None and not all(isinstance(ep.get(k), int) and not isinstance(ep.get(k), bool) and ep[k] >= 0
                                  for k in ("season", "episode")):
        del out["episode"]
    if not isinstance(out.get("title"), str):
        out["title"] = ""
    return out


_WORD = re.compile(r"[a-z0-9]+")


_COMMON = {"that", "this", "with", "from", "were", "was", "have", "been", "they", "their", "there", "which", "when",
           "what", "into", "about", "after", "before", "only", "also", "than", "then", "them", "film", "movie",
           "scene", "here", "made", "came", "many", "more", "most", "some", "used", "while"}


def _words(text: str) -> set[str]:
    out = set()
    for w in _WORD.findall(text.lower().replace("'", "")):
        if len(w) > 3 and w not in _COMMON:
            out.add(w[:-1] if w.endswith("s") and len(w) > 4 else w)  # "giants" and "giant" are the same word
    return out


# The community has nothing and there's no AI to ask: say what a person can do, not what failed.
NO_VIDEO = "Can't see the video file. Check folder mappings in Settings."
LINKED_AWAY = "This video is a link to "
LINK_HELP = "If that file is still there, add its folder to Factrack's container too, at the same path."
CANT_SEE = (NO_VIDEO, LINKED_AWAY)  # how every message about a video this container can't see begins
LOOKING_UP = "Looking up which title this is, by its name. Its facts come by themselves once that's known."
LOOK_UP_LATER = ("This title couldn't be looked up by its name just now. The next check of your folders tries again, or "
                 "use Fix match below.")
NOTHING_YET = ("Nobody has added this title to the community yet. You can add the first ones yourself, or "
               "set up an AI in Settings to write them.")
NOTHING_HERE = "This server has no facts of its own for this title, and community facts are switched off in Settings."
OWN_NOT_SHOWN = ("This server has facts of its own for this title, but Where facts come from, in Settings, is Community "
                 "only, so players don't show them.")

# How a title's status line says where its notes came from.
ORIGIN_WORDS = {"community": "from the community", "generated": "written by AI", "edited": "edited here",
                "imported": "imported", "restored": "restored from a backup"}



def _all_words(note: dict) -> list[str]:
    """A fact's words in every language it has."""
    translations = note.get("translations")
    texts = [note.get("text")] + [t.get("text") for t in (translations.values() if isinstance(translations, dict) else [])
                                  if isinstance(t, dict)]
    return [t for t in texts if isinstance(t, str)]


NONE_PROVED = "The AI found no facts that its sources prove. Try again later, or add facts of your own"


def showing(shown: int, total: int, level: str, origin: str | None, hidden: int) -> str:
    """A title's status line: "Showing 12 of 15 notes (Heavy), written by AI. 2 left out: ..."."""
    if not total and origin == "generated":
        return NONE_PROVED
    return f"Showing {shown} of {total} facts ({level.title()})" + (
        f", {ORIGIN_WORDS[origin]}" if origin in ORIGIN_WORDS else "") + (
        f". {hidden} left out: their scenes aren't in this copy" if hidden else "")


NEAR_MS = 5 * 60_000


def same_fact(a: str, b: str, near: bool = False) -> bool:
    """Do two notes say the same thing? Most of the shorter note's telling words appear in the other; for two notes
    within five minutes of each other (near), a third of them is enough, which catches paraphrases."""
    # Keep all scripts for exact comparisons. Two different Japanese notes can
    # otherwise both reduce to an empty string, or just the same year.
    tokens = re.findall(r"[^\W_]+", a.lower())
    if a == b or (tokens and tokens == re.findall(r"[^\W_]+", b.lower())):
        return True
    wa, wb = _words(a), _words(b)
    short = min(len(wa), len(wb))
    if short < 3:
        return False  # too few telling words to judge a rewording: treat as different
    shared = len(wa & wb)
    return (short >= 4 and shared / short >= 0.5) or (near and shared >= 3 and shared / short >= 0.3)


def _near(a: dict, b: dict) -> bool:
    x, y = a.get("start_ms"), b.get("start_ms")
    return isinstance(x, int) and isinstance(y, int) and abs(x - y) <= NEAR_MS


def same_note_fact(a: dict, b: dict) -> bool:
    return same_fact(str(a.get("text") or ""), str(b.get("text") or ""), near=_near(a, b))


def on_their_clock(own: dict, community: dict) -> dict:
    """For a copy with no dialogue to fit facts to (a second copy of a film, without subtitles): this server's notes
    are timed on the copy they were written or edited on, which is no better a guess for this copy than the
    community's own clock, and merging on ours leaves every community note out (its times can't be moved without
    dialogue). So the copy of a title with one edited fact showed that fact alone, while the copy of a title nobody
    edited showed them all. Here ours go on the community's clock instead: a note the community also has takes its
    time there, the rest keep theirs, and the merge then adds the community's notes as they are."""
    runtime = lambda b: (b.get("reference") or {}).get("runtime_ms")  # noqa: E731
    if runtime(own) == runtime(community):
        return own
    theirs = {n["id"]: n for n in community.get("notes") or [] if fk_usable(n)}
    notes = []
    for n in own.get("notes") or []:
        there = theirs.get(n.get("id")) if isinstance(n, dict) else None
        if there is not None:
            n = dict(n, **{k: copy.deepcopy(there[k]) for k in ("start_ms", "duration_ms", "anchor") if k in there})
        notes.append(n)
    return dict(own, notes=notes, reference=copy.deepcopy(community.get("reference") or {}))


def checked_wins(own: dict, community: list[dict]) -> dict:
    """An own note that is still unchecked AI gives way to the community's note with the same id once a person has
    checked that one (reviewed, or in its official ranking). That is the same rule community_first uses for twins
    with other ids. Usually ours is the AI's first draft of a note we shared, and the community has since corrected,
    retimed and checked it. Only the view changes: ours stays saved, and a note a person wrote or checked here stays."""
    checked = {i for b in community for i in b.get("official") or [] if isinstance(i, str)}
    checked |= {n["id"] for b in community for n in b.get("notes") or []
                if isinstance(n, dict) and "id" in n and n.get("reviewed") is True}
    notes = own.get("notes") or []
    keep = [n for n in notes if not (n.get("id") in checked and unchecked(n))]
    if len(keep) == len(notes):
        return own
    return dict(own, notes=keep)  # the ranking keeps its place: the id now means the community's note


def community_first(merged: dict | None, community: list[dict]) -> dict | None:
    """This server's merge (Charles, 2026-12-01): reviewed community notes lead the ranking; this server's own notes
    (usually AI-written) follow and fill the gaps, and an own note that repeats a community note is left out.
    Own notes stay saved untouched; this only shapes what is shown."""
    if not merged:
        return merged
    theirs = {n["id"] for b in community for n in b.get("notes") or [] if isinstance(n, dict) and "id" in n}
    ranked = {i for b in community for i in b.get("official") or [] if isinstance(i, str)}
    # Checked: in the community's master, or marked reviewed by a person there (a master isn't needed for that).
    ranked |= {n["id"] for b in community for n in b.get("notes") or []
               if isinstance(n, dict) and "id" in n and n.get("reviewed") is True}
    notes = merged.get("notes") or []
    shared = [n for n in notes if n.get("id") in theirs]
    if not shared:
        return merged
    mine = [n for n in notes if n.get("id") not in theirs]
    # When one of ours and a community note say the same thing, the community's wins once a person has checked it
    # (reviewed, or in its official ranking). Until then, ours stays, because an unreviewed note doesn't play under the official set:
    # that is where a note you shared sits while it waits for review.
    drop = set()
    for n in mine:
        twins = [c for c in shared if same_note_fact(n, c)]
        if any(c["id"] in ranked for c in twins):
            drop.add(id(n))
        else:
            drop.update(id(c) for c in twins)
    keep = [n for n in notes if id(n) not in drop]
    ids = {n.get("id") for n in keep}
    official = [i for i in merged.get("official") or [] if i in ids]
    out = dict(merged, notes=keep)
    out["official"] = [i for i in official if i in theirs] + [i for i in official if i not in theirs]
    return out


def _same_note(a: dict | None, b: dict | None, timing: bool = False) -> bool:
    """Is a note unchanged? Its words, kind, proof and spoiler flag (and, with timing, its moment)."""
    if not a or not b:
        return False
    keys = ("text", "category", "sources", "spoiler", "lang", "translations") + (("start_ms", "anchor") if timing else ("start_ms",))
    return all(a.get(k) == b.get(k) for k in keys)
