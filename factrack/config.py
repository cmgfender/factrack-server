"""Settings and on-disk storage. Everything lives in one folder (/config in Docker)."""

from __future__ import annotations

import hashlib
import json
import logging
import errno
import os
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .addresses import masked, sign_in

TRACK_KEY = re.compile(r"(movies/(tt\d{1,12}|tmdb-\d{1,12})|tv/(tt\d{1,12}|tmdb-\d{1,12}|tvdb-\d{1,12})/s\d{2,4}e\d{2,5})")

log = logging.getLogger("factrack")

DEFAULT_COMMUNITY = "https://raw.githubusercontent.com/cmgfender/factrack/dist"  # built from main by CI


def _in_address(url: str) -> list[str]:
    """The keys a notification address holds: a bot's token, an app's token, a user key (see notify.address)."""
    return [m for pair in re.findall(r"/bot([^/?]+)/|[?&](?:token|user)=([^&]+)", url) for m in pair if m] + sign_in(url)


@dataclass
class Settings:
    setup_complete: bool = False
    client_id: str = ""
    plex_url: str = ""
    plex_token: str = ""
    plex_name: str = ""
    plex_verify_tls: bool = False  # Plex's local https certs often don't match the LAN IP
    libraries: list[str] = field(default_factory=list)  # section keys to process
    # Server and address fingerprints for item status. Credentials and names are never used here.
    media_profiles: dict = field(default_factory=dict)
    path_mappings: dict[str, str] = field(default_factory=dict)  # plex path -> local path
    media_roots: list[str] = field(default_factory=lambda: ["/media"])
    # Jellyfin and Emby (experimental): the same shape as Plex. libraries are their library ids.
    jellyfin_url: str = ""
    jellyfin_token: str = ""
    jellyfin_user_id: str = ""
    jellyfin_name: str = ""
    jellyfin_libraries: list[str] = field(default_factory=list)
    emby_url: str = ""
    emby_token: str = ""
    emby_user_id: str = ""
    emby_name: str = ""
    emby_libraries: list[str] = field(default_factory=list)
    # Plain folders of video files (experimental): folders inside the container to read, such as /media/Movies
    media_folders: list[str] = field(default_factory=list)
    # The owner's own picks for files: {file path: {"key": title path, "title", "year"}}
    file_matches: dict = field(default_factory=dict)
    opensubtitles_api_key: str = ""  # optional: lets a file's hash say what it is before its name is searched
    community_enabled: bool = True
    community_url: str = DEFAULT_COMMUNITY
    community_repo: str = "cmgfender/factrack"  # where "Share with the community" sends notes
    # More note repositories, read after the default one: [{"name", "repo", "url", "enabled"}]
    community_extra: list = field(default_factory=list)
    # GitHub token for reading private note repositories. Sent only to GitHub hosts.
    github_token: str = ""
    ai_provider: str = "none"  # none | anthropic | gemini | openai | ollama
    ai_model: str = ""
    ai_base_url: str = ""
    ai_api_key: str = ""  # the key for ai_provider
    # Each provider's own key and model, kept when you switch away so switching back restores them
    ai_api_keys: dict = field(default_factory=dict)
    ai_profiles: dict = field(default_factory=dict)  # provider -> {"model", "base_url"}
    notes_set: str = "official"  # official (the ranked master) | all (every community note)
    notes_level: str = "medium"  # light | medium | heavy | maximalist (every note, and the AI fills empty stretches)
    fill_every_s: int = 120  # Maximalist: a stretch of dialogue this long with no note is filled
    notes_lang: str = "en"
    notes_categories: list = field(default_factory=list)  # categories or groups to show (trivia, goofs, details, other); empty: all
    first_version: str = ""  # the release this server was set up with; Settings hides What's new from before it
    notes_spoilers: bool = True  # False leaves out notes that give away something later in the film
    notes_source: str = "both"  # server (only this server's notes) | both (plus new community notes) | community
    # Research on the web too: besides Wikipedia, the pages it cites and (with Claude or Gemini) what a web search
    # finds. Every note still needs a word-for-word quote from a page the server itself read; never trivia sites.
    research_web: bool = False
    max_notes: int = 40  # how many notes the AI may write per title; levels then pick from them
    min_gap_s: int = 30
    verify_notes: bool = True
    sub_lang: str = "zxx"  # trivia-only track
    sub_combined: bool = True  # also write a dialogue + trivia track
    sub_combined_lang: str = "mis"
    # Codes the two tracks had before (kept by update_settings): files of ours still under one are leftovers
    sub_codes_past: list = field(default_factory=list)
    sub_names_used: bool = False  # files named for Jellyfin or Emby (Film.Factrack.zxx.srt) were written: look for those too
    sub_prefix: str = "ⓘ "
    # Notifications (notify.py): one address, set with its own button in Settings. It works like a password.
    notify_url: str = ""
    notify_kind: str = ""  # one of notify.KINDS; empty: told from the address
    notify_facts: bool = True
    notify_problems: bool = True
    auto_new_media: bool = True
    nightly_scan: bool = True  # the scheduled check for new titles
    schedule_every_h: int = 24  # how often the scheduled checks run: 1, 6, 12, 24 or 168 (weekly)
    schedule_hour: int = 3  # the hour (0-23, server time) they start from
    community_updates: bool = True  # the scheduled check also brings new community notes to finished titles
    auto_publish: bool = True  # write new AI notes to Plex at once; off: they wait for "Send to Plex"
    # When the AI may write notes for a title the community hasn't covered (community notes are always free):
    # new (as soon as a title is added) | play (the first time someone plays it) | ask (only when you press the button)
    ai_when: str = "new"
    ai_daily_limit: int = 10  # most titles the AI writes on its own per day; 0 means no limit
    ai_monthly_limit: int = 100  # per calendar month; 0 means no limit
    app_generate: bool = True  # on by default (owner's choice): apps (like Factrack for Apple TV) may ask the AI to write notes for a title someone
    # is about to watch; it counts toward the limits above
    ui_password_hash: str = ""  # optional password for these pages (pbkdf2); empty: no password
    session_secret: str = ""  # signs the sign-in cookie; made when a password is first set
    webhook_key: str = ""  # the secret part of the Plex webhook address; made at first start

    def public(self) -> dict:
        d = asdict(self)
        for secret in ("plex_token", "ai_api_key", "github_token", "jellyfin_token", "emby_token", "opensubtitles_api_key",
                       "notify_url"):
            d[secret + "_set"] = bool(d.pop(secret))
        d["ai_api_keys_set"] = sorted(k for k, v in d.pop("ai_api_keys").items() if v)
        d["ui_password_set"] = bool(d.pop("ui_password_hash"))
        d.pop("session_secret")
        d.pop("media_profiles")
        for k in ("plex_url", "jellyfin_url", "emby_url", "ai_base_url", "community_url"):  # (each may hold a password)
            d[k] = masked(d[k])
        d["ai_profiles"] = {k: {**p, "base_url": masked(p.get("base_url"))} for k, p in d["ai_profiles"].items()}
        d["community_extra"] = [{**e, "name": masked(e.get("name")), "url": masked(e.get("url"))}
                                for e in d["community_extra"] if isinstance(e, dict)]
        d["webhook_path"] = "/api/v1/plex/webhook?key=" + d.pop("webhook_key")  # shown on the Settings page
        return d

    def secrets(self) -> list[str]:
        return [self.plex_token, self.ai_api_key, self.github_token, self.session_secret, self.webhook_key,
                self.jellyfin_token, self.emby_token, self.opensubtitles_api_key, self.notify_url, *_in_address(self.notify_url), *self.ai_api_keys.values(),
                *(p for url in self.addresses() for p in sign_in(url))]

    def addresses(self) -> list[str]:
        """Every address that may have a user name and password in it."""
        extra = [e.get("url") for e in self.community_extra if isinstance(e, dict)]
        return [self.plex_url, self.jellyfin_url, self.emby_url, self.ai_base_url, self.community_url, *extra,
                *(p.get("base_url") for p in self.ai_profiles.values() if isinstance(p, dict))]

    @staticmethod
    def media_profile(kind: str, url: str, server_id: str = "", user: str = "", previous: dict | None = None) -> dict:
        """Return a new profile without changing live settings. The first server keeps the
        original, unprefixed status keys. A stable server ID follows a change of address."""
        profile = previous or {}
        addresses = dict(profile.get("addresses", {}))
        servers = dict(profile.get("servers", {}))

        def fingerprint(field, value):
            return hashlib.sha256(json.dumps([kind, field, value, user]).encode()).hexdigest()

        address = fingerprint("url", url.rstrip("/"))
        server = fingerprint("id", server_id) if server_id else None
        if server and server in servers:
            scope = servers[server]
        elif address in addresses and (not server or addresses[address] not in servers.values()):
            # We may be learning the ID of a server configured before IDs were recorded.
            scope = addresses[address]
        else:
            scope = (server or address) if addresses else ""
        addresses[address] = scope
        if server:
            servers[server] = scope
        return {"scope": scope, "addresses": addresses, "servers": servers}

    def sources(self) -> list[str]:
        """Where this server's media is: one place only (plex, jellyfin, emby or files). Connecting another place
        replaces it; if an old settings file still names several, the first in this order wins."""
        out = []
        if self.plex_url and self.plex_token:
            out.append("plex")
        for k in ("jellyfin", "emby"):
            if getattr(self, f"{k}_url") and getattr(self, f"{k}_token"):
                out.append(k)
        if self.media_folders:
            out.append("files")
        return out[:1]


# Settings whose every entry is text, whose every value is text, or whose every value is a table of its own
_TEXT_LISTS = ("libraries", "media_roots", "jellyfin_libraries", "emby_libraries", "media_folders", "notes_categories",
               "sub_codes_past")
_TEXT_TABLES = ("path_mappings", "ai_api_keys")
_TABLES_OF_TABLES = ("media_profiles", "file_matches", "ai_profiles")
# Settings that are one of a few words. Any other failed every request for facts, or every change of a setting.
_ONE_OF = {"notes_source": ("community", "server", "both"), "notes_set": ("official", "all"),
           "notes_level": ("light", "medium", "heavy", "maximalist"),
           "ai_provider": ("none", "anthropic", "gemini", "openai", "ollama"), "ai_when": ("new", "play", "ask")}


_HALF_CHARACTER = re.compile(rb"\\u[dD]|\xed[\xa0-\xbf]")


def read_json(body: bytes | bytearray, **how):
    """A repository's file (or one of ours), as JSON. Half a character (an emoji cut in two: "\\ud83d" without its other half,
    or the same as bytes) can be read, but nothing can send or save it: one in one fact and the list of every title
    answered 500."""
    data = json.loads(bytes(body), **how)
    if _HALF_CHARACTER.search(body):
        text = json.dumps(data, ensure_ascii=False)
        whole = text.encode("utf-8", "replace").decode("utf-8")  # half a character becomes "?"
        if whole != text:
            return json.loads(whole, **how)
    return data


class ConfigNotWritable(OSError):
    """The settings folder can't be created or written: the server can't run without it."""

    def __init__(self, root: Path, cause: OSError):
        who = f"user {os.getuid()}, group {os.getgid()}" if hasattr(os, "getuid") else "this user"
        if cause.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", None)):
            # (a full disk was reported as a permission problem, with a chown that fixes nothing)
            return super().__init__(
                f"Factrack can't start: the disk holding its settings folder {root} is full. Free some space (on "
                "Unraid: the disk or pool holding appdata), then start the container again. Nothing was lost.")
        if cause.errno == errno.EROFS:
            return super().__init__(
                f"Factrack can't write to its settings folder {root}: it is read-only here. Make the Config path "
                "read/write (no :ro on the -v line; on Unraid, Access Mode: Read/Write in the template), then start the "
                "container again. If it already is, the disk may have failed or been set read-only by the system.")
        super().__init__(
            f"Factrack can't write to its settings folder {root} ({cause.strerror or cause}). It runs as {who}. "
            "Check that the folder exists and that this user may write to it: on Unraid, the Config path in the "
            "template (usually /mnt/user/appdata/factrack) and the PUID/PGID settings. To fix it, give the folder to "
            "that user (on Unraid: chown -R 99:100 /mnt/user/appdata/factrack), or set PUID=0 to run as root.")


# The names _write_text and write_replacing (track.py) write under until a file is whole
UNFINISHED = re.compile(r"\.(factrack-[0-9a-f]{24}|.+\.\d+\.\d+)\.tmp|\.factrack-write-test-[0-9a-f]{6}")


def remove_if_old(path: Path, seconds: int = 600) -> None:
    """Remove an unfinished file nobody can be writing any more."""
    try:
        if time.time() - path.lstat().st_mtime > seconds:
            path.unlink()
    except OSError:
        pass


class Store:
    disk_full = False  # started on a full disk (see __init__)
    _unreadable: set = set()  # damaged files no copy could be made of, so each is reported once

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root or os.environ.get("FACTRACK_CONFIG", "./data"))
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            (self.root / "tracks").mkdir(exist_ok=True)
            probe = self.root / f".write-test.{os.getpid()}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as e:  # the commonest first-run trouble on a NAS: say what to change, not a traceback
            # A full disk on a server that was set up before: start anyway. Apps and players keep getting their
            # facts, every page still opens, and each save says the disk is full until there is room again.
            if not (e.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", None)) and (self.root / "settings.json").is_file()):
                raise ConfigNotWritable(self.root, e) from e
            self.disk_full = True
            log.error("The disk holding Factrack's settings folder %s is full. Factrack is running, but nothing can "
                      "be saved until there is room: free some space (on Unraid: the disk or pool holding appdata).",
                      self.root)
        self._lock = threading.RLock()
        # Bound memory even in large libraries. Only the final disk operations need these locks.
        self._track_locks = [threading.RLock() for _ in range(128)]
        from .backup import put_back
        put_back(self.root)
        self._clear_unfinished()
        self.settings = self._load_settings()
        self.notify_revision = 0  # removing and then re-adding the same address starts a new queue
        self.load_state(self._read_json(self.root / "state.json", {}))
        self._state_dirty, self._state_wake, self._state_io = False, threading.Event(), threading.Lock()
        self._state_size, self._state_written = 0, 0.0  # of state.json, and when

    def _clear_unfinished(self) -> None:
        """Files that were being written when the power went or the container was killed. They stayed for good. Not a
        recent one: a command (factrack doctor, a restore) may run beside the server."""
        for folder, _, names in os.walk(self.root):
            for name in names:
                if UNFINISHED.fullmatch(name):
                    remove_if_old(Path(folder, name))

    def load_state(self, state: dict) -> None:
        self.state: dict[str, dict] = {k: v for k, v in state.items() if isinstance(v, dict)}
        for entry in self.state.values():  # a damaged list of paths stopped every scan
            files = entry.get("files")
            if "files" in entry and not (isinstance(files, list) and all(isinstance(p, str) for p in files)):
                del entry["files"]
            if not isinstance(entry.get("sidecar"), (str, type(None))):
                entry["sidecar"] = None
            for k in ("status", "message", "trigger", "queued_by", "before"):  # the same few sentences, thousands of times
                if type(entry.get(k)) is str:
                    entry[k] = sys.intern(entry[k])

    # settings
    def _load_settings(self) -> Settings:
        raw = self._read_json(self.root / "settings.json", {})
        if not isinstance(raw, dict):
            log.error("settings.json isn't a settings file; starting from defaults (the old file is kept as .broken)")
            self._keep_broken(self.root / "settings.json")
            raw = {}
        defaults, known = Settings(), {}
        for k, v in raw.items():  # a hand-edited or older file: keep what fits, say what doesn't
            if k not in Settings.__dataclass_fields__:
                continue
            want = getattr(defaults, k)
            if isinstance(want, bool):
                ok = isinstance(v, bool)
            elif isinstance(want, (int, float)):
                # (JSON's 1e999 reads as infinity, which has no whole number: the server didn't start)
                ok = isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e15
                v = type(want)(v) if ok else v
            else:
                ok = isinstance(v, type(want))
            # What is inside a list or a table, too: "media_roots": [7] passed as a list and stopped every scan.
            if ok and k in _TEXT_LISTS:
                ok = all(isinstance(x, str) for x in v)
            elif ok and k in _TEXT_TABLES:
                ok = all(isinstance(x, str) for x in v.values())
            elif ok and k in _TABLES_OF_TABLES:
                ok = all(isinstance(x, dict) for x in v.values())
            elif ok and k in _ONE_OF:
                ok = v in _ONE_OF[k]
            if ok:
                known[k] = v
            else:
                log.warning("settings.json: %s should be %s, not %r; using the default", k, type(want).__name__, v)
        s = Settings(**known)
        if s.ai_api_key and s.ai_provider != "none" and s.ai_provider not in s.ai_api_keys:
            s.ai_api_keys[s.ai_provider] = s.ai_api_key  # settings from before keys were kept per provider
        if self._move_off_retired_models(s):
            self._write_json(self.root / "settings.json", asdict(s), private=True)
        elif (self.root / "settings.json").exists():
            try:  # saved by an older version, readable by anyone who can read the share
                os.chmod(self.root / "settings.json", 0o600)
            except OSError:
                pass
        return s

    @staticmethod
    def _move_off_retired_models(s: Settings) -> bool:
        """A saved model its provider has retired would only fail: move it, and any put-away provider's model, to
        the replacement. True if anything changed."""
        from .llm import replacement_model

        changed = False
        if new := replacement_model(s.ai_provider, s.ai_model, s.ai_base_url):
            log.warning("The AI model %s has been retired by its provider; switched to %s", s.ai_model, new)
            s.ai_model, changed = new, True
        profiles = {}
        for prov, prof in s.ai_profiles.items():
            if isinstance(prof, dict) and (new := replacement_model(prov, prof.get("model") or "", prof.get("base_url") or "")):
                log.warning("The saved %s model %s has been retired by its provider; switched to %s",
                            prov, prof.get("model"), new)
                prof, changed = {**prof, "model": new}, True
            profiles[prov] = prof
        s.ai_profiles = profiles
        return changed

    def save_settings(self) -> None:
        with self._lock:
            self._write_json(self.root / "settings.json", asdict(self.settings), private=True)

    def update_settings(self, **changes) -> Settings:
        """Changed and saved together: if saving fails (a full disk), nothing changes, in memory either."""
        with self._lock:
            before = {k: getattr(self.settings, k) for k in changes if k in Settings.__dataclass_fields__}
            retired = [before[k] for k in ("sub_lang", "sub_combined_lang") if k in before and before[k] != changes[k]]
            if retired and "sub_codes_past" not in changes:
                before["sub_codes_past"] = self.settings.sub_codes_past
                past = [c for c in self.settings.sub_codes_past if isinstance(c, str)]
                changes = dict(changes, sub_codes_past=list(dict.fromkeys(past + retired))[-12:])
            for k in before:
                setattr(self.settings, k, changes[k])
            try:
                self.save_settings()
            except OSError:
                for k, v in before.items():
                    setattr(self.settings, k, v)
                raise
            if any(k in before and before[k] != changes[k] for k in ("notify_url", "notify_kind")):
                self.notify_revision += 1
            return self.settings

    # AI usage: one entry per title the AI wrote notes for
    def add_usage(self, **entry) -> None:
        with self._lock:
            log = self._read_json(self.root / "usage.json", [])
            log.append(entry)
            self._write_json(self.root / "usage.json", log[-5000:])

    def usage(self, now: float | None = None) -> dict:
        import time as _t
        now = now or _t.time()
        # A hand-edited row without a proper time is left out, rather than stopping every AI run and the panel.
        log = [r for r in self._read_json(self.root / "usage.json", [])
               if isinstance(r, dict) and type(r.get("time")) in (int, float) and 0 <= r["time"] < 1e11]
        day = _t.strftime("%Y-%m-%d", _t.localtime(now))
        month = day[:7]
        def total(rows):
            num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0  # noqa: E731
            return {"titles": len(rows), "calls": sum(num(r.get("calls")) for r in rows),
                    "tokens": int(sum(num(r.get("chars")) for r in rows)) // 4}  # about 4 characters a token
        today = [r for r in log if _t.strftime("%Y-%m-%d", _t.localtime(r["time"])) == day]
        this_month = [r for r in log if _t.strftime("%Y-%m", _t.localtime(r["time"])) == month]
        auto = lambda rows: sum(1 for r in rows if not r.get("manual"))  # noqa: E731
        return {"today": total(today), "month": total(this_month), "auto_today": auto(today),
                "auto_month": auto(this_month), "recent": log[-20:][::-1],
                "daily_limit": self.settings.ai_daily_limit, "monthly_limit": self.settings.ai_monthly_limit}

    # per-item status (keyed by Plex ratingKey)
    # state.json holds every title's status: megabytes on a big TV library. Written whole on every change (each
    # progress step, each title queued), it was most of the server's disk writes and held the lock others wait on
    # (65 ms a change at 20,000 episodes, more on a parity array). Changes now reach the disk together, at most
    # STATE_WRITE_S after they're made (later for a big file, see below), and at exit.
    STATE_WRITE_S = 1.0
    STATE_BYTES_S = 200_000  # and on average no faster than this: a big library's file is megabytes, whole each time,
    #                          and a long job changes it every second. An SD card or an old disk has other work to do

    def state_key(self, key: str) -> str:
        """An item ID is local to a server. Public IDs and title-based note files stay unchanged."""
        if key.startswith("file-"):
            return key
        kind = key.split("-", 1)[0] if key.startswith(("jellyfin-", "emby-")) else "plex"
        scope = self.settings.media_profiles.get(kind, {}).get("scope")
        return f"@{scope}:{key}" if scope else key

    def set_states(self, updates: dict[str, dict]) -> None:
        """Several titles' fields at once, written in one go."""
        if not updates:
            return
        with self._lock:
            for key, fields in updates.items():
                self.state.setdefault(self.state_key(key), {}).update(fields)
            self._state_changed()

    def move_state(self, old_key: str, new_key: str) -> None:
        """What is known of a title goes to its new id (the media app gave it one), and the old entry goes."""
        with self._lock:
            st = self.state.pop(self.state_key(old_key), None)
            if st is not None:
                self.state[self.state_key(new_key)] = st
                self._state_changed()

    def drop_state(self, key: str) -> None:
        with self._lock:
            if self.state.pop(self.state_key(key), None) is not None:
                self._state_changed()

    def set_state(self, rating_key: str, **fields) -> dict:
        with self._lock:
            st = self.state.setdefault(self.state_key(rating_key), {})
            st.update(fields)
            self._state_changed()
            return st

    def _state_changed(self) -> None:
        self._state_dirty = True
        if self.STATE_WRITE_S <= 0:
            self.flush_state()
            return
        if not getattr(self, "_state_writer", None):
            import atexit
            self._state_writer = threading.Thread(target=self._write_state_later, daemon=True, name="state-writer")
            self._state_writer.start()
            atexit.register(self.flush_state)
        self._state_wake.set()

    def _write_state_later(self) -> None:
        while True:
            self._state_wake.wait()
            self._state_wake.clear()
            rest = min(60, self._state_size / self.STATE_BYTES_S) - (time.monotonic() - self._state_written)
            time.sleep(max(self.STATE_WRITE_S, rest))
            try:
                self.flush_state()
            except OSError as e:  # a full or read-only disk: say so, keep the changes, try again at the next one
                log.error("Couldn't save the titles' status: %s", e)

    def flush_state(self) -> None:
        """Write the titles' status now if anything changed. Turned into text under the lock, written outside it."""
        with self._state_io:
            with self._lock:
                if not self._state_dirty:
                    return
                self._state_dirty = False
                text = json.dumps(self.state, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
            try:
                self._write_text(self.root / "state.json", text)
                self._state_size, self._state_written = len(text), time.monotonic()
            except OSError:
                self._state_dirty = True
                raise

    def get_state(self, rating_key: str) -> dict:
        return self.state.get(self.state_key(rating_key), {})

    # tracks, stored in the same layout as the community repo
    def track_lock(self, track_key: str):
        """Serialize commits to the same notes, including different copies of one movie."""
        return self._track_locks[hash(track_key) % len(self._track_locks)]

    def track_path(self, track_key: str) -> Path:
        """Where a title's own notes live. Only keys shaped like the ones Plex items make (movies/tt0111161,
        movies/tmdb-550, tv/tt0903747/s01e02) are accepted, so no request can reach a file outside tracks/."""
        if not isinstance(track_key, str) or not TRACK_KEY.fullmatch(track_key):
            raise KeyError(f"not a track id: {track_key!r}")
        return self.root / "tracks" / f"{track_key}.json"

    def load_track(self, track_key: str) -> dict | None:
        """The title's bundle (older single-file tracks are upgraded as they're read)."""
        from .track import as_bundle
        p = self.track_path(track_key)
        t = self._read_json(p, None) if p.exists() else None
        t = as_bundle(t) if isinstance(t, dict) and t else None
        if t is not None:  # edited by hand, or from a damaged backup: one wrong list failed every list of titles
            notes = t.get("notes") if isinstance(t.get("notes"), list) else []
            whole = [n for n in notes if isinstance(n, dict) and isinstance(n.get("id"), str)]
            if len(whole) != len(notes) or not isinstance(t.get("notes"), list):
                t = dict(t, notes=whole)
            if not isinstance(t.get("official", []), list):
                t = dict(t, official=[])
            for k, kind in (("ids", dict), ("reference", dict), ("rejected", list), ("generated", dict)):
                if t.get(k) is not None and not isinstance(t[k], kind):
                    t = {a: b for a, b in t.items() if a != k}
        return t

    def save_track(self, track_key: str, track: dict) -> Path:
        with self.track_lock(track_key):
            p = self.track_path(track_key)
            p.parent.mkdir(parents=True, exist_ok=True)
            self._write_json(p, track)
            return p

    def replace_if_current(self, track_key: str, expected: dict | None, updated: dict | None, *, backup=False) -> bool:
        """Never write a background result over an edit made while it was being prepared."""
        with self.track_lock(track_key):
            if self.load_track(track_key) != expected:
                return False
            if backup and expected is not None:
                self.backup_track(track_key)
            if updated is None:
                self.delete_track(track_key)
            else:
                self.save_track(track_key, updated)
            return True

    KEEP_BACKUPS = 20

    def backup_track(self, track_key: str) -> None:
        with self.track_lock(track_key):
            p = self.track_path(track_key)
            if p.exists():
                self._copy_backup(p)
                self._trim_backups(p)

    @staticmethod
    def _copy_backup(p: Path) -> None:
        import shutil
        dest = _new_backup(p)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            shutil.copy2(p, tmp)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)

    def _trim_backups(self, p: Path) -> None:
        # Prune only after a successful operation. An old copy that cannot be
        # removed should not make a completed restore look as if it failed.
        for _, old in sorted(_backup_files(p), reverse=True)[self.KEEP_BACKUPS:]:
            try:
                old.unlink(missing_ok=True)
            except OSError as e:
                log.warning("Couldn't remove old backup %s: %s", old, e)

    def backups(self, track_key: str) -> list[dict]:
        """A title's backup files (made by Regenerate, Replace and older cleanups), newest first."""
        p = self.track_path(track_key)
        out = []
        for stamp, b in _backup_files(p):
            data = self._read_json(b, {})
            notes = data.get("notes") if isinstance(data, dict) else None
            out.append({"id": b.name[len(p.stem) + 1:-4], "time": stamp, "notes": len(notes) if isinstance(notes, list) else 0})
        return sorted(out, key=lambda x: -x["time"])

    def restore_backup(self, track_key: str, backup_id: str) -> None:
        """Put a backup back as this title's notes. What's there now becomes a backup first, so this can be undone."""
        with self.track_lock(track_key):
            if not backup_id.isdigit():
                raise ValueError("unknown backup")
            p = self.track_path(track_key)
            b = p.with_suffix(f".{backup_id}.bak")
            if not b.exists():
                raise FileNotFoundError(backup_id)
            data = self._read_json(b, None)
            if not isinstance(data, dict):
                raise ValueError("that backup can't be read")
            if p.exists():
                self._copy_backup(p)
            self.save_track(track_key, data)
            self._trim_backups(p)

    def delete_track(self, track_key: str) -> None:
        with self.track_lock(track_key):
            p = self.track_path(track_key)
            if p.exists():
                p.rename(_new_backup(p))
                self._trim_backups(p)

    def load_layer(self, track_key: str) -> dict:
        """What this server changed about a title's community notes: {"hidden": [note ids]}."""
        with self.track_lock(track_key):
            layer = self._read_json(self.track_path(track_key).with_suffix(".layer"), {})
        if "hidden" in layer and not (isinstance(layer["hidden"], list) and all(isinstance(i, str) for i in layer["hidden"])):
            layer = dict(layer, hidden=[i for i in layer["hidden"] if isinstance(i, str)] if isinstance(layer["hidden"], list) else [])
        return layer

    def save_layer(self, track_key: str, layer: dict) -> None:
        with self.track_lock(track_key):
            p = self.track_path(track_key).with_suffix(".layer")
            p.parent.mkdir(parents=True, exist_ok=True)
            self._write_json(p, layer)

    def save_edits(self, track_key: str, track: dict | None, layer: dict) -> None:
        """Commit the hidden IDs and local notes together, undoing the layer if the note write fails."""
        with self.track_lock(track_key):
            previous = self.load_layer(track_key)
            changed = previous.get("hidden", []) != layer.get("hidden", [])
            path = self.track_path(track_key).with_suffix(".layer")
            rollback = None
            try:
                if changed and path.exists():
                    # Prepare the old bytes while space is still available. Rename them
                    # back without another data write if the disk fills during the save.
                    import tempfile
                    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".layer-", delete=False) as tmp:
                        rollback = Path(tmp.name)
                        tmp.write(path.read_bytes())
                        os.fchmod(tmp.fileno(), path.stat().st_mode & 0o777)
                if changed:
                    self.save_layer(track_key, layer)
                try:
                    if track is None:
                        self.delete_track(track_key)
                    else:
                        self.save_track(track_key, track)
                except OSError:
                    if rollback:
                        # Keep the recovery file if even renaming it fails.
                        recovery, rollback = rollback, None
                        recovery.replace(path)
                    elif changed:
                        path.unlink(missing_ok=True)
                    raise
            finally:
                if rollback:
                    rollback.unlink(missing_ok=True)

    def all_tracks(self) -> dict[str, Path]:
        base = self.root / "tracks"
        return {str(p.relative_to(base))[:-5]: p for p in base.rglob("*.json")}

    # cache/: subtitles read out of videos or downloaded from the media server, and their timing checks. All of it
    # can be made again, but a library's worth adds up (a new copy each time a subtitle file changes, and temporary
    # folders a crash or a stopped container left behind), so old files go.
    CACHE_MAX_AGE_DAYS = 180
    CACHE_MAX_BYTES = 2 * 1024 ** 3
    CACHE_KEEP = frozenset({"track-list.json"})

    def prune_cache(self, now: float | None = None) -> tuple[int, int]:
        """Remove cache files unused for CACHE_MAX_AGE_DAYS, then the oldest until the cache is under CACHE_MAX_BYTES,
        and temporary folders over a day old. Returns (files removed, bytes freed). Never raises."""
        import shutil
        import time as _t
        now = now or _t.time()
        cache = self.root / "cache"
        removed = freed = 0
        try:
            entries = list(cache.iterdir())
        except OSError:
            return 0, 0
        files = []
        for p in entries:
            try:
                st = p.lstat()
                if p.is_dir() and not p.is_symlink():
                    if now - st.st_mtime > 86400:  # tempfile folders: never in use this long
                        shutil.rmtree(p, ignore_errors=True)
                        removed += 1
                    continue
                if p.name in self.CACHE_KEEP or p.name.startswith("."):
                    continue
                files.append((max(st.st_mtime, st.st_atime), st.st_size, p))
            except OSError:
                continue
        files.sort()
        total = sum(size for _, size, _ in files)
        for used, size, p in files:
            if now - used <= self.CACHE_MAX_AGE_DAYS * 86400 and total <= self.CACHE_MAX_BYTES:
                break
            try:
                p.unlink()
            except OSError:
                continue
            removed, freed, total = removed + 1, freed + size, total - size
        if removed:
            log.info("Cache: removed %d old file%s (%.1f MB)", removed, "" if removed == 1 else "s", freed / 1e6)
        return removed, freed

    # files the name couldn't settle: what a lookup by hash or name found (or that it found nothing, and when)
    def lookups(self) -> dict:
        """Read once, then kept in memory (the Library asks for every file's on each refresh). A copy: don't edit."""
        with self._lock:
            if getattr(self, "_lookups", None) is None:
                got = self._read_json(self.root / "lookups.json", {})
                # One damaged row must not stop a folder scan or its retry queue.
                self._lookups = {path: hit for path, hit in got.items()
                                 if isinstance(hit, dict) and isinstance(hit.get("ids", {}), dict)
                                 and type(hit.get("at", 0)) in (float, int) and 0 <= hit.get("at", 0) < 1e11
                                 and type(hit.get("v", 0)) is int}
                if len(self._lookups) != len(got):
                    log.warning("Ignoring %d damaged file matches", len(got) - len(self._lookups))
            return dict(self._lookups)

    def lookup(self, path: str) -> dict | None:
        """One file's, without a copy of all of them."""
        with self._lock:
            if getattr(self, "_lookups", None) is None:
                self.lookups()
            return self._lookups.get(path)

    def save_lookup(self, path: str, found: dict) -> None:
        """One file's, as they come in one after another. The whole file is written each time, so when it is big not
        for every one: 10,000 episodes without an id in their names wrote 12 GB, enough to wear out an SD card.
        flush_lookups() writes what is left; what a power cut loses is only looked up again."""
        with self._lock:
            big = getattr(self, "_lookups_size", 0) / self.STATE_BYTES_S
            if time.monotonic() - getattr(self, "_lookups_written", float("-inf")) >= min(60, big):
                self.save_lookups({path: found})
                return
            self.lookup(path)  # (reads them, the first time)
            self._lookups[path] = found
            if not hasattr(self, "_lookups_at_exit"):
                import atexit
                self._lookups_at_exit = atexit.register(self.flush_lookups)
            self._lookups_dirty = True

    def flush_lookups(self) -> None:
        with self._lock:
            if getattr(self, "_lookups_dirty", False):
                self.save_lookups({})

    def save_lookups(self, found: dict[str, dict]) -> None:
        with self._lock:
            updated = self.lookups()
            updated.update(found)
            path = self.root / "lookups.json"
            self._write_json(path, updated)
            self._lookups, self._lookups_dirty = updated, False
            self._lookups_size, self._lookups_written = path.stat().st_size, time.monotonic()

    @staticmethod
    def _read_json(path: Path, default):
        """The file's contents, or `default` when it's missing or damaged. With a default of {} or [], a file holding
        another kind of value (a bad hand edit) counts as damaged too: every caller expects that kind."""
        try:
            data = read_json(path.read_bytes())
        except FileNotFoundError:
            return default
        except (ValueError, OSError, RecursionError) as e:  # damaged (a crash mid-write on an old version, a bad hand edit)
            if Store._keep_broken(path):
                log.error("%s can't be read (%s); a copy is kept next to it as .broken", path.name, e)
            return default
        if default is not None and not isinstance(data, type(default)):
            if Store._keep_broken(path):
                log.error("%s holds %s, not %s; a copy is kept next to it as .broken", path.name, type(data).__name__,
                          type(default).__name__)
            return default
        return data

    @staticmethod
    def _keep_broken(path: Path) -> bool:
        """Keep a damaged file before anything overwrites it, so nothing is lost for good. One copy per damaged
        version of the file, named by when it was last changed: a damaged file is read again and again (a title's
        notes on every refresh of its page), and a new copy and a new error line each time filled the disk and the
        log. False when this version already has its copy."""
        import shutil
        try:
            copy = path.with_name(f"{path.name}.broken-{int(path.stat().st_mtime)}")
            if copy.exists():
                return False
            shutil.copy2(path, copy)
        except OSError:  # can't even be looked at (permissions): say so once, not on every read
            if str(path) in Store._unreadable:
                return False
            Store._unreadable.add(str(path))
        return True

    @staticmethod
    def _write_json(path: Path, data, private: bool = False) -> None:
        """Write the whole file or nothing (see _write_text).
        private: readable by this server's own user only (settings.json holds the Plex token and AI keys)."""
        Store._write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", private)

    @staticmethod
    def _write_text(path: Path, text: str, private: bool = False) -> None:
        """Write the whole file or nothing: a power cut mid-save leaves the old file, never half a file."""
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # no two writers share one
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
        try:
            with open(fd, "w", encoding="utf-8") as f:
                if private:
                    os.fchmod(fd, 0o600)  # also when an old temp file was left with wider rights
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(path)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            if e.errno and e.filename is None:  # a full disk (see write_replacing in track.py)
                raise OSError(e.errno, e.strerror, str(path)) from e
            raise


def _backup_files(p: Path):
    for b in p.parent.glob(p.stem + ".*.bak"):
        ts = b.name[len(p.stem) + 1:-4]
        if ts.isdecimal():
            yield int(ts), b


def _new_backup(p: Path) -> Path:
    """Keep undo in save order even after a clock correction or a move to another NAS."""
    latest = max((stamp for stamp, _ in _backup_files(p)), default=0)
    return p.with_suffix(f".{max(int(time.time()), latest + 1)}.bak")
