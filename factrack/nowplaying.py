"""Now playing (SPEC 10.1): what the media server is playing, for the viewer's own phones and web pages.

Every player that streams from Plex, Jellyfin or Emby reports its position to that server a few times a minute, so
the server knows what is playing whatever the app (the Plex app, Infuse, Plezy, a smart TV, Factrack for Apple TV).
This module reads those sessions, keeps a smooth position between reports, pairs devices, and sends hooks.
What someone is watching is private: only paired devices see it, and nothing about it is written to disk.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .addresses import usable
from .plex import _int, _rows, text

log = logging.getLogger("factrack.nowplaying")

POLL_S = 2.0            # how often the media server's sessions are read while someone is following
IDLE_AFTER_S = 90       # stop reading them this long after the last device asked
JUMP_MS = 1_500         # a report this far from where the clock had it is a seek (SPEC 10.2)
HOOK_EVERY_S = 300      # a hook hears at least this often while something plays
STALE_MS = 30_000       # same limit as the Now Playing page for an unchanged playing position
UPCOMING_MS = 600_000   # a hook gets the notes this far ahead
PAIR_TTL_S = 300        # a pairing code lasts this long
MAX_PENDING = 5
MAX_PENDING_EACH = 2   # waiting requests from one address
MAX_DEVICES = 20
SEEN_SAVE_S = 600        # when a device was last here is written down this often; in between it is only remembered
MAX_HOOKS = 3
STATES = ("playing", "paused", "buffering")


# ---------------------------------------------------------------- reading sessions

def plex_sessions(mc: dict, version_for=None) -> list[dict]:
    """Plex's /status/sessions, read with the owner's token, as sessions (SPEC 10.1 members, without timing).
    The owner's own playback is user 1 on their server; Plex Home members and friends have other ids."""
    out = []
    for m in _rows(mc, "Metadata"):
        if m.get("type") not in ("movie", "episode"):
            continue
        player, user, sess = (m.get(k) if isinstance(m.get(k), dict) else {} for k in ("Player", "User", "Session"))
        state = player.get("state")
        if state not in STATES:
            continue
        episode = ({"show": text(m.get("grandparentTitle")) or None, "season": _int(m.get("parentIndex")),
                    "number": _int(m.get("index"))} if m.get("type") == "episode" else None)
        # (a player let in without signing in, on Plex's list of allowed networks, can come with an empty User)
        who = str(user.get("id") or player.get("userID") or "")
        out.append({"id": str(sess.get("id") or m.get("sessionKey") or player.get("machineIdentifier") or ""),
                    "mine": who == "1",
                    "user": {"id": who, "name": text(user.get("title"))},
                    "player": {"id": str(player.get("machineIdentifier") or ""),
                               "name": text(player.get("title")) or text(player.get("device")),
                               "product": text(player.get("product"))},
                    "item": str(m.get("ratingKey") or ""), "title": text(m.get("title")), "episode": episode,
                    "state": state, "position_ms": max(0, _int(m.get("viewOffset")) or 0), "rate": 1.0})
        if version_for:
            version = version_for(out[-1]["item"], m)
            if version is not None:
                out[-1]["media_version"] = version
    return [s for s in out if s["id"] and s["item"]]


def server_sessions(rows, user_id: str, copy_for=None, alias_of=None) -> list[dict]:
    """Jellyfin's or Emby's /Sessions as sessions. Mine: signed in as the user this server reads the library as."""
    me = (user_id or "").replace("-", "").lower()
    out = []
    for r in rows if isinstance(rows, list) else []:
        it = r.get("NowPlayingItem") if isinstance(r, dict) else None
        if not isinstance(it, dict):
            continue
        # alias_of(id): (the library's title, where this file starts in it) for a version or later part of a title that
        # plays as an item of its own. Jellyfin calls that one "Video", so it looked as if nothing was playing.
        known, start = (alias_of(it.get("Id")) if alias_of else None) or (None, 0)
        if it.get("Type") not in ("Movie", "Episode") and known is None:
            continue
        ps = r.get("PlayState") if isinstance(r.get("PlayState"), dict) else {}
        rate = ps.get("PlaybackRate")
        item, slot = copy_for(it, ps) if copy_for else (str(it.get("Id") or ""), None)
        episode = ({"show": text(it.get("SeriesName")) or None, "season": _int(it.get("ParentIndexNumber")),
                    "number": _int(it.get("IndexNumber"))} if it.get("Type") == "Episode" else None)
        if episode is None and known is not None and known.kind == "episode":
            # A separate version or part may be reported as a plain Video.
            episode = {"show": known.show_title or None, "season": known.season, "number": known.episode}
        out.append({"id": str(r.get("Id") or ""),
                    "mine": bool(me) and str(r.get("UserId") or "").replace("-", "").lower() == me,
                    "user": {"id": str(r.get("UserId") or "").replace("-", "").lower(), "name": text(r.get("UserName"))},
                    "player": {"id": str(r.get("DeviceId") or ""), "name": text(r.get("DeviceName")),
                               "product": text(r.get("Client"))},
                    "item": item, "title": text(it.get("Name")) if known is None else known.title, "episode": episode,
                    "state": "paused" if ps.get("IsPaused") else "playing",
                    "position_ms": start + max(0, (_int(ps.get("PositionTicks")) or 0) // 10_000),
                    "rate": float(rate) if type(rate) in (int, float) and 0 < rate <= 100 else 1.0})
        if slot is not None:
            out[-1]["media_version"] = slot
    return [s for s in out if s["id"] and s["item"]]


# ---------------------------------------------------------------- the watcher

class Watcher:
    """Keeps what is playing, with a position that runs on between the players' reports.

    fetch() returns sessions as plex_sessions gives them. A player reports only every few seconds, so a position is
    taken to be as of the moment it changed; the answer moves it on by the time since, while playing."""

    def __init__(self, fetch, library: str, key_for=None, fitted_for=None, clock=time.monotonic):
        self.fetch, self.library, self.clock = fetch, library, clock
        self.key_for = key_for or (lambda item: None)
        self.fitted_for = fitted_for or (lambda item, version=None: None)
        self._lock = threading.Lock()
        self._seen: dict[str, dict] = {}  # session id -> session with "at" (when its position last changed)
        self._announced: dict[str, dict] = {}  # clocks at the last version change
        self.version = 0                  # goes up whenever a session starts, stops, changes state or jumps
        self.error: str | None = None
        self._demand_until = 0.0
        self._last_poll = float("-inf")
        self._last_report = float("-inf")  # a push can reset _last_poll without interrupting observation
        self._reading = False
        self._poll_started = self._poll_applied = 0
        self._people: dict[str, str] = {}
        self.kicked = threading.Event()

    def kick(self) -> None:
        """The media server said something changed (a play, pause, stop or seek): read the sessions now instead
        of at the next poll."""
        self._last_poll = float("-inf")
        self.kicked.set()

    def wanted(self) -> None:
        """A device is following: keep reading sessions for a while."""
        self._demand_until = self.clock() + IDLE_AFTER_S

    def busy(self) -> bool:
        return self.clock() < self._demand_until

    def poll(self) -> bool:
        """Read the sessions once. True when something changed that a follower must hear at once."""
        # The web page, event streams and background watcher may ask at the same time.
        # Never let an older response undo a stop, change of copy or seek.
        with self._lock:
            self._poll_started += 1
            order, now = self._poll_started, self.clock()
        failure = None
        try:
            got = self.fetch()
        except (httpx.HTTPError, OSError, ValueError) as e:
            failure = e
        changed = False
        with self._lock:
            if order < self._poll_applied:
                return False
            self._poll_applied = order
            if failure is not None:
                if self.error is None:
                    log.warning("Couldn't read what's playing: %s", failure)
                self.error = "Couldn't reach the media server to see what's playing."
                self._last_poll = now  # wait a poll interval before asking an offline server again
                return False
            self.error = None
            # None defers a first report until the active Plex copy can be identified.
            # An empty list is different: it is a confirmed stop.
            self._reading = got is None
            if self._reading:
                self._last_poll = now
                return False
            cold = (now - self._last_report) * 1000 > STALE_MS
            self._last_report = now
            fresh = {}
            for s in got:
                u = s.get("user") or {}
                if u.get("id") and (u["id"] in self._people or len(self._people) < 200):
                    self._people[u["id"]] = u.get("name") or self._people.get(u["id"], "")
                old = self._seen.get(s["id"])
                # The first Plex offset may predate our first poll by a whole player
                # reporting interval. Keep following it, but don't claim a confirmed clock yet.
                mid_play = self.library == "plex" and s["state"] == "playing" and s["position_ms"] > 0
                if (old is None or old["item"] != s["item"] or old["rate"] != s["rate"]
                        or old["player"].get("id") != s["player"].get("id")
                        or old.get("media_version") != s.get("media_version")
                        or old["mine"] != s["mine"] or old.get("user") != s.get("user")):
                    changed = True
                    fresh[s["id"]] = dict(s, at=now, waiting_for_position=mid_play)
                    continue
                if s["state"] == old["state"] and s["position_ms"] == old["position_ms"]:
                    # A previously delivered schedule must be cleared as soon as the
                    # player goes stale, even if the next periodic refresh is minutes away.
                    stale = s["state"] == "playing" and int((now - old["at"]) * 1000) > STALE_MS
                    changed = changed or (stale and not old.get("stale"))
                    fresh[s["id"]] = dict(s, at=old["at"], stale=stale,
                                          waiting_for_position=old.get("waiting_for_position", False))
                    continue
                # A moving report can be one poll old. A paused or buffering
                # clock stands still, so a short seek needs no such allowance.
                tolerance = JUMP_MS + (POLL_S * 1000 if s["state"] == "playing" else 0)
                # Followers still run the clock from the last announcement.
                # Small slips can add up even if two adjacent reports agree.
                jumped = any(abs(s["position_ms"] - self._position(base, now)) > tolerance
                             for base in (old, self._announced[s["id"]]))
                # A fresh reading after a frozen player must restart notifications even
                # if the new position happens to agree with the projected clock.
                resumed = old["state"] == "playing" and (now - old["at"]) * 1000 > STALE_MS
                changed = changed or jumped or resumed or s["state"] != old["state"]
                fresh[s["id"]] = dict(s, at=now, waiting_for_position=cold and mid_play)
            if set(fresh) != set(self._seen):
                changed = True
            self._seen = fresh
            self._last_poll = now
            if changed:
                self._announced = fresh  # snapshots are replaced, never edited
                self.version += 1
        return changed

    @staticmethod
    def _position(s: dict, now: float) -> int:
        if s["state"] != "playing":
            return s["position_ms"]
        return s["position_ms"] + int((now - s["at"]) * 1000 * s["rate"])

    def hook_version(self) -> int | None:
        """Only a confirmed report may trigger notifications. An outage is not a stop."""
        with self._lock:
            return None if self.error or self._reading else self.version

    def people(self) -> dict[str, str]:
        """Everyone seen playing since the server started: user id -> name (kept in memory only)."""
        with self._lock:
            return dict(self._people)

    @staticmethod
    def follows(s: dict, follow) -> bool:
        """Whether a device that follows `follow` counts this session as its own: "mine" (the account the server
        reads the library as, the default), "everyone" (a household sharing one phone), or a list of user ids
        (a Plex Home member or a Jellyfin user following their own profile)."""
        if follow == "everyone":
            return True
        if isinstance(follow, list) and follow:
            return (s.get("user") or {}).get("id") in follow
        return bool(s["mine"])

    def answer(self, mine_only: bool = True, follow=None, *, for_browser: bool = False) -> dict:
        """SPEC 10.1's now-playing answer: the paired device's own sessions (see follows), newest first."""
        # Resolve each visible copy once outside the lock. A seek, profile change or
        # stop during the lookup must take effect before we send the position.
        with self._lock:
            if self._reading:
                return {"sessions": [], "reading": True}
            copies = dict.fromkeys((s["item"], s.get("media_version")) for s in self._seen.values()
                                   if not mine_only or self.follows(s, follow))
        info = {}
        for item, slot in copies:
            fit = self.fitted_for(item) if slot is None else self.fitted_for(item, slot)
            info[item, slot] = self.key_for(item), fit

        with self._lock:
            if self._reading:
                return {"sessions": [], "reading": True}
            rows = sorted(self._seen.values(), key=lambda s: -s["at"])
            now = self.clock()
        out = []
        for s in rows:
            mine = self.follows(s, follow)
            if mine_only and not mine:
                continue
            slot = s.get("media_version")
            # A newly selected copy gets its own metadata on the next poll.
            key, fit = info.get((s["item"], slot), (None, None))
            out.append({"id": s["id"], "mine": mine, "player": dict(s["player"]), "library": self.library,
                        "item": s["item"], "key": key, "title": s["title"],
                        "episode": s["episode"], "state": s["state"], "position_ms": self._position(s, now),
                        "age_ms": int((now - s["at"]) * 1000), "rate": s["rate"],
                        "fitted": fit,
                        "notes_url": f"/api/v1/media/{self.library}/{s['item']}/notes"})
            if for_browser and s.get("waiting_for_position"):
                out[-1]["waiting_for_position"] = True
            if slot is not None:
                out[-1]["media_version"] = slot
                out[-1]["notes_url"] += f"?version={slot}"
        return {"sessions": out}


# ---------------------------------------------------------------- paired devices

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Devices:
    """Phones and other devices the owner allowed to see what is playing. Tokens are kept only as hashes."""

    def __init__(self, root: Path, clock=time.time):
        self.path = Path(root) / "devices.json"
        self.clock = clock
        self._lock = threading.RLock()
        self.pending: dict[str, dict] = {}
        self.invites: dict[str, float] = {}  # sha256 of a QR invite -> when it runs out
        self._seen_saved = float("-inf")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            listed = data.get("devices", [])
            if not isinstance(listed, list):
                raise ValueError("no list of devices in it")
            listed = [d for d in listed if isinstance(d, dict) and d.get("token_sha256")]
            self.devices = [d for d in listed if self._whole(d)]
            if len(self.devices) != len(listed):
                # (one entry that isn't whole failed the Settings page's list of devices, and every device's requests)
                log.error("devices.json holds %d paired device(s) that can't be read; they are left out, and a copy "
                          "of the file is kept next to it as .broken", len(listed) - len(self.devices))
                self._keep_broken()
        except FileNotFoundError:
            self.devices = []
        except (OSError, ValueError, AttributeError, RecursionError) as e:
            # Damaged: keep a copy before the next pairing writes over it, so paired phones can be put back by hand.
            log.error("devices.json can't be read (%s); a copy is kept next to it as .broken", e)
            self._keep_broken()
            self.devices = []

    def reload(self) -> None:
        """Read the file again after a backup was put back."""
        with self._lock:
            fresh = Devices(self.path.parent, self.clock)
            self.devices, self.pending, self.invites = fresh.devices, {}, {}

    @staticmethod
    def _whole(d: dict) -> bool:
        """A paired device as this server wrote it (the file may have been edited by hand, or cut short)."""
        hooks = d.setdefault("hooks", [])
        return (isinstance(d["token_sha256"], str) and isinstance(d.get("id"), str) and bool(d["id"])
                and isinstance(d.get("name"), str) and isinstance(d.get("created"), int)
                and isinstance(d.get("last_seen"), (int, type(None))) and isinstance(hooks, list)
                and all(isinstance(h, dict) and isinstance(h.get("id"), str) and isinstance(h.get("url"), str)
                        for h in hooks))

    def _keep_broken(self) -> None:
        try:
            import shutil
            shutil.copy2(self.path, self.path.with_name(f"devices.json.broken-{int(self.path.stat().st_mtime)}"))
        except OSError:
            pass

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"devices": self.devices}, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    @contextmanager
    def _change(self):
        """Changed and saved together (with the lock held): when saving fails (a full disk), nothing changed. A phone that
        never got its token was listed as paired, and a removed one that was let in no more came back at the next start."""
        before = [(d, copy.deepcopy(d)) for d in self.devices]
        try:
            yield
            self._save()
        except OSError:
            for d, was in before:
                d.clear()
                d.update(was)
            self.devices = [d for d, _ in before]
            raise

    def _sweep(self) -> None:
        now = self.clock()
        for r, p in list(self.pending.items()):
            if p["expires"] < now and p["state"] == "waiting":
                p["state"] = "expired"
            if p["expires"] + PAIR_TTL_S < now:
                del self.pending[r]

    def start(self, name: str, origin: str = "") -> dict:
        name = " ".join(str(name or "").split())[:60]
        if not name:
            raise ValueError("Send the device's name, so the server's owner knows what they're allowing.")
        with self._lock:
            self._sweep()
            waiting = [p for p in self.pending.values() if p["state"] == "waiting"]
            # One address may hold only a couple of places: anyone can ask, and filling every place would stop
            # the owner's own phone pairing for five minutes at a time.
            if origin and sum(p.get("origin") == origin for p in waiting) >= MAX_PENDING_EACH:
                raise PermissionError("This device already has a pairing request waiting. Approve it on the "
                                      "server's Settings page, or wait a few minutes.")
            if len(waiting) >= MAX_PENDING:
                raise PermissionError("Too many devices are waiting to be paired. Try again in a few minutes, or "
                                      "scan the QR code on the server's Settings page.")
            request = secrets.token_urlsafe(18)
            code = f"{secrets.randbelow(1_000_000):06d}"
            self.pending[request] = {"name": name, "code": code, "expires": self.clock() + PAIR_TTL_S,
                                     "state": "waiting", "token": None, "origin": origin}
            return {"request": request, "code": code, "expires_in": PAIR_TTL_S}

    def status(self, request: str) -> dict | None:
        with self._lock:
            self._sweep()
            p = self.pending.get(request)
            if p is None:
                return None
            out = {"state": p["state"]}
            if p["state"] == "approved" and p["token"]:
                out["token"], p["token"] = p["token"], None  # given out once
            return out

    def waiting(self) -> list[dict]:
        """For the owner's page: devices asking to pair now."""
        with self._lock:
            self._sweep()
            return [{"request": r, "name": p["name"], "code": p["code"],
                     "expires_in": max(0, int(p["expires"] - self.clock()))}
                    for r, p in self.pending.items() if p["state"] == "waiting"]

    def decide(self, request: str, approve: bool) -> bool:
        with self._lock:
            self._sweep()
            p = self.pending.get(request)
            if p is None or p["state"] != "waiting":
                return False
            if not approve:
                p["state"] = "refused"
                return True
            if len(self.devices) >= MAX_DEVICES:
                raise PermissionError(f"This server already has {MAX_DEVICES} paired devices. Remove one first.")
            token = secrets.token_urlsafe(32)
            with self._change():
                self.devices.append({"id": secrets.token_hex(6), "name": p["name"], "token_sha256": _hash(token),
                                     "created": int(self.clock()), "last_seen": None, "hooks": []})
            p["state"], p["token"] = "approved", token
            return True

    INVITE_TTL_S = 600

    def invite(self) -> dict:
        """A one-time code the owner shows as a QR code on the Settings page: the phone that scans it is paired at
        once, with no code to compare. Already approved by being on the owner's page, so it is kept short-lived and
        single-use, and only its hash is held."""
        with self._lock:
            now = self.clock()
            self.invites = {h: t for h, t in getattr(self, "invites", {}).items() if t > now}
            if len(self.invites) >= MAX_PENDING:
                self.invites.pop(min(self.invites, key=self.invites.get))
            code = secrets.token_urlsafe(18)
            self.invites[_hash(code)] = now + self.INVITE_TTL_S
            return {"invite": code, "expires_in": self.INVITE_TTL_S}

    def redeem(self, code: str, name: str) -> str | None:
        """Pair the device that scanned an invite: its token, or None when the code is wrong, used or expired."""
        name = " ".join(str(name or "").split())[:60] or "Phone"
        with self._lock:
            invites = getattr(self, "invites", {})
            h = _hash(str(code or ""))
            expires = next((t for k, t in invites.items() if hmac.compare_digest(k, h)), None)
            if expires is None:
                return None
            if expires < self.clock():
                invites.pop(h, None)
                return None
            if len(self.devices) >= MAX_DEVICES:
                raise PermissionError(f"This server already has {MAX_DEVICES} paired devices. Remove one first.")
            token = secrets.token_urlsafe(32)
            with self._change():
                self.devices.append({"id": secrets.token_hex(6), "name": name, "token_sha256": _hash(token),
                                     "created": int(self.clock()), "last_seen": None, "hooks": []})
            invites.pop(h, None)  # used up only once the phone is paired
            return token

    def check(self, authorization: str | None) -> dict | None:
        """The paired device a request's `Authorization: Bearer {token}` belongs to, or None."""
        if not authorization or not authorization.lower().startswith("bearer "):
            return None
        got = _hash(authorization[7:].strip())
        with self._lock:
            for d in self.devices:
                if hmac.compare_digest(got, d["token_sha256"]):
                    now = int(self.clock())
                    if not d.get("last_seen") or now - d["last_seen"] > 60:
                        d["last_seen"] = now
                        if not 0 <= now - self._seen_saved < SEEN_SAVE_S:
                            self._seen_saved = now
                            try:
                                self._save()
                            except OSError as e:  # (a full disk: no reason to turn a paired phone away)
                                log.warning("Couldn't note when %s was last here: %s", d["name"], e)
                    return d
        return None

    def listing(self) -> list[dict]:
        with self._lock:
            return [{"id": d["id"], "name": d["name"], "created": d["created"], "last_seen": d.get("last_seen"),
                     "hooks": len(d.get("hooks") or []), "follow": d.get("follow", "mine")} for d in self.devices]

    def set_follow(self, device_id: str, follow) -> bool:
        """Whose playback a device follows: "mine", "everyone" or a list of user ids (at most 20)."""
        if follow not in ("mine", "everyone"):
            if not (isinstance(follow, list) and 0 < len(follow) <= 20
                    and all(isinstance(u, str) and 0 < len(u) <= 64 for u in follow)):
                raise ValueError('follow must be "mine", "everyone" or a list of user ids')
        with self._lock:
            for d in self.devices:
                if d["id"] == device_id:
                    with self._change():
                        d["follow"] = follow
                    return True
        return False

    def remove(self, device_id: str) -> bool:
        with self._lock:
            keep = [d for d in self.devices if d["id"] != device_id]
            if len(keep) == len(self.devices):
                return False
            with self._change():
                self.devices = keep
            return True

    def add_hook(self, device: dict, url: str) -> dict:
        parts = urlsplit(url or "")
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or not usable(url):
            raise ValueError("url must be an https address")
        if _inside_address(parts.hostname):
            # A hook is for a push service on the internet (a phone's Lock Screen relay). Pointed at this server's own
            # network, a paired device could make the server POST to the router or another box's admin page.
            raise ValueError("url must be an address on the internet, not on this server's own network")
        if self.resolves_inside(parts.hostname):
            raise ValueError("url must be an address on the internet, not on this server's own network")
        with self._lock:
            if len(device.setdefault("hooks", [])) >= MAX_HOOKS:
                raise PermissionError(f"A device may have at most {MAX_HOOKS} hooks. Delete one first.")
            hook = {"id": secrets.token_hex(6), "url": url}
            with self._change():
                device["hooks"].append(hook)
            return {"id": hook["id"]}

    def resolves_inside(self, host: str) -> bool:
        """Where a hook's name leads (tests replace this)."""
        return _resolves_inside(host)

    def delete_hook(self, device: dict, hook_id: str) -> bool:
        with self._lock:
            hooks = device.get("hooks") or []
            keep = [h for h in hooks if h["id"] != hook_id]
            if len(keep) == len(hooks):
                return False
            with self._change():
                device["hooks"] = keep
            return True

    def hooks(self) -> list[tuple[str, object]]:
        """Every hook, with whose playback its device follows: a hook hears what its own device's event stream
        would (SPEC 10.1), never another device's choice."""
        with self._lock:
            return [(h["url"], d.get("follow", "mine")) for d in self.devices for h in d.get("hooks") or []]


def _inside_address(host: str) -> bool:
    """localhost, a bare machine name, a home-network name, or a private, loopback or link-local IP address."""
    import ipaddress
    host = host.strip("[]").rstrip(".").lower()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or "." not in host or host.endswith(
            (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".localhost"))
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return not ip.is_global


def _resolves_inside(host: str) -> bool:
    """True when a name that looks public leads to this server's own network: any address it resolves to is
    private, loopback or link-local (a name pointed at 192.168.1.1, or a number written another way, 0x7f.1).
    A name that doesn't resolve right now says nothing, and the send fails by itself."""
    import ipaddress
    import socket
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host.strip("[]"), None, proto=socket.IPPROTO_TCP)}
    except (OSError, UnicodeError):
        return False
    for addr in found:
        try:
            ip = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError:
            continue
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global:
            return True
    return False


def upcoming(notes: list[dict], position_ms: int) -> list[dict]:
    """The notes on screen at position_ms or starting in the next UPCOMING_MS, for a hook (SPEC 10.1)."""
    return [n for n in notes if isinstance(n, dict) and isinstance(n.get("start_ms"), int)
            and isinstance(n.get("duration_ms"), int)
            and n["start_ms"] + n["duration_ms"] > position_ms and n["start_ms"] <= position_ms + UPCOMING_MS]


class Follow:
    """Runs the watcher while anyone follows, and sends hooks. One per server."""

    def __init__(self, watcher_for, devices: Devices, notes_for, transport: httpx.BaseTransport | None = None):
        self.watcher_for, self.devices, self.notes_for = watcher_for, devices, notes_for
        self.client = httpx.Client(timeout=5, transport=transport, follow_redirects=False)
        self._sent: dict[tuple[str, str], tuple[Watcher, int, float]] = {}
        self._stop = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="now-playing-hook")
        self._sending: dict[str, tuple] = {}
        self._retry: dict[tuple[str, str], tuple] = {}
        self._futures: list = []

    def flush(self, timeout: float = 10) -> None:
        """Wait for the hooks being sent (tests, shutdown)."""
        for f in list(self._futures):
            f.result(timeout=timeout)

    def tick(self) -> None:
        w = self.watcher_for()
        if w is None:
            return
        hooks = self.devices.hooks()
        active = {(url, json.dumps(follow, sort_keys=True)) for url, follow in hooks}
        # Only the polling thread updates delivery state. A completed future
        # acknowledges exactly the watcher, version and audience it sent.
        for url, (future, key, watcher, version, attempted, failures) in list(self._sending.items()):
            if not future.done():
                continue
            del self._sending[url]
            if key not in active:
                continue
            ok, finished = future.result()
            if ok:
                self._sent[key] = (watcher, version, attempted)
                self._retry.pop(key, None)
            else:
                delay = min(60, 2 ** min(failures + 1, 6))
                self._retry[key] = (watcher, version, finished + delay, failures + 1)
        self._retry = {k: v for k, v in self._retry.items() if k in active}
        self._sent = {key: value for key, value in self._sent.items() if key in active}
        if not (w.busy() or hooks):
            return
        w.poll()
        if not hooks:
            return
        # Each hook hears what its own device follows ("mine", "everyone" or chosen people), as that device's
        # event stream does: a phone following one household member's profile must not be sent the owner's.
        version = w.hook_version()
        if version is None:
            return
        now = time.monotonic()
        answers: dict[str, dict] = {}
        due: dict[tuple[str, str], dict] = {}
        for url, follow in hooks:
            if url in self._sending:
                continue  # The next tick must still send the latest state, including a stop.
            fk = json.dumps(follow, sort_keys=True)
            if fk not in answers:
                answers[fk] = w.answer(follow=follow)
            if answers[fk].get("reading"):
                continue  # wait for the first real report. An empty notification would end the countdown.
            retry = self._retry.get((url, fk))
            if retry and retry[0] is w and retry[1] == version:
                if now < retry[2]:
                    continue
                due[url, fk] = answers[fk]
                continue
            previous = self._sent.get((url, fk))
            if previous and previous[0] is w and previous[1] == version:
                # The schedule covers ten minutes of movie time. At double
                # speed it runs out in five wall minutes, with no margin for
                # delivery. Refresh for the fastest playing screen in this group.
                fastest = max((s["rate"] for s in answers[fk]["sessions"] if s["state"] == "playing"), default=0)
                if not fastest or (now - previous[2]) * max(1, fastest) < HOOK_EVERY_S:
                    continue
            due[url, fk] = answers[fk]
        if not due:
            return
        notes: dict[tuple[str, int | None], list] = {}
        for fk in dict.fromkeys(fk for _, fk in due):
            for s in answers[fk]["sessions"]:
                if s["state"] != "playing" or s["age_ms"] > STALE_MS:
                    continue
                item, slot = s["item"], s.get("media_version")
                if (item, slot) not in notes:
                    try:
                        notes[item, slot] = (self.notes_for(item) if slot is None else self.notes_for(item, slot)) or []
                    except Exception as e:  # no notes for this title: the hook still hears what's playing
                        log.debug("no notes for hook: %s", e)
                        notes[item, slot] = []
        # Fitting notes can take long enough for another poll to report a stop, a
        # seek or a lost connection. Leave delivery pending for the next tick.
        if w.hook_version() != version:
            return
        # Sent alongside, never in this loop: a slow or dead hook (5 s each) must not hold up following for anyone.
        for url, fk in due:
            if url in self._sending:
                continue
            retry = self._retry.get((url, fk))
            failures = retry[3] if retry and retry[0] is w and retry[1] == version else 0
            future = self._pool.submit(self._post, url, fk, w, version, notes)
            self._futures = [f for f in self._futures if not f.done()] + [future]
            self._sending[url] = (future, (url, fk), w, version, now, failures)

    def _post(self, url: str, fk: str, watcher: Watcher, version: int, notes: dict) -> tuple[bool, float]:
        # Name resolution can stall while playback stops, seeks or changes
        # viewers. Finish it before taking the final snapshot and checking it.
        if self._stop.is_set() or watcher.hook_version() != version:
            return False, time.monotonic()
        if getattr(self.devices, "resolves_inside", _resolves_inside)(urlsplit(url).hostname or ""):
            # The name was public when the hook was added and has since been pointed at this network.
            log.warning("Now-playing hook at %s now leads to this server's own network: not sent",
                        urlsplit(url).hostname)
            return False, time.monotonic()
        # Fitting and waiting for a worker both take time. Read the current clock
        # from memory at delivery, without another poll or another subtitle fit.
        follow = json.loads(fk)
        body = dict(watcher.answer(follow=follow), upcoming={})
        for s in body["sessions"]:
            if s["state"] == "playing":
                track = notes.get((s["item"], s.get("media_version")), [])
                body["upcoming"][s["id"]] = ([] if s["age_ms"] > STALE_MS
                                              else upcoming(track, s["position_ms"]))
        # A stop, seek, outage or change of receiver can invalidate queued work.
        if (self._stop.is_set() or self.watcher_for() is not watcher or (url, follow) not in self.devices.hooks()
                or watcher.hook_version() != version):
            return False, time.monotonic()
        try:
            response = self.client.post(url, json=body)
            response.raise_for_status()
            return True, time.monotonic()
        except Exception as exc:  # (not only httpx.HTTPError: an unusable address raises others, and tick() would stop there)
            log.warning("Now-playing hook failed at %s (%s)", urlsplit(url).hostname, type(exc).__name__)
            return False, time.monotonic()

    def run(self) -> None:
        while not self._stop.is_set():
            w = None
            try:
                w = self.watcher_for()
            except Exception:
                log.exception("now playing")
            if w is not None:
                w.kicked.wait(POLL_S)  # a push from the media server wakes it at once
                w.kicked.clear()
            elif self._stop.wait(POLL_S):
                return
            try:
                self.tick()
            except Exception:
                log.exception("now playing")

    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True, name="now-playing").start()

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------- pushes from Plex

PUSH_RETRY_S = 10
PUSH_MISSING_S = 600


def plex_pushes(client: httpx.Client, watcher: "Watcher", alive, sleep=time.sleep) -> None:
    """While anyone follows, listen to Plex's own notifications (the event stream Plex's apps use) and read the
    sessions as soon as a player starts, pauses, stops or seeks, instead of up to a poll later. Polling carries on
    regardless, so a Plex that doesn't send them loses nothing. Runs until `alive()` is false."""
    while alive():
        if not watcher.busy():
            sleep(2)
            continue
        opened = time.monotonic()
        try:
            with client.stream("GET", "/:/eventsource/notifications", params={"filters": "playing"},
                               timeout=httpx.Timeout(10, read=90)) as r:
                if r.status_code != 200:
                    log.info("Plex sent no play notifications (%s): reading every %s s instead", r.status_code, POLL_S)
                    sleep(PUSH_MISSING_S)
                    continue
                for line in r.iter_lines():
                    if not alive() or not watcher.busy():
                        break
                    if line.startswith("data:"):  # asked for "playing" notifications only (start, pause, seek, stop)
                        watcher.kick()
            if time.monotonic() - opened < PUSH_RETRY_S and alive() and watcher.busy():
                sleep(PUSH_RETRY_S)  # Plex (or a proxy before it) closed the stream at once: don't reconnect in a loop
        except (httpx.HTTPError, OSError) as e:
            log.debug("Plex notifications stopped: %s", e)
            sleep(PUSH_RETRY_S)
