"""Tell the owner what happened while they were away: new facts, and trouble only they can fix.

One message per batch, never one per title: the first look at a library adds hundreds at once. A message goes to the one
address in Settings (a chat, a push service, or any program that takes JSON), and nothing is sent until one is set.
What a service needs besides an address (Gotify's app token, Telegram's chat) is kept inside it, so there is one secret.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit

import httpx

from .addresses import pasted, trouble as no_answer, usable

log = logging.getLogger("factrack")

NAMES = {"discord": "Discord", "slack": "Slack", "telegram": "Telegram", "pushover": "Pushover", "ntfy": "ntfy",
         "gotify": "Gotify", "apprise": "Apprise", "json": "The address"}
KINDS = tuple(NAMES)
PUSHOVER = "https://api.pushover.net/1/messages.json"
TELEGRAM = "https://api.telegram.org"
QUIET_S = 30          # after the last title, once nothing else is waiting
WAIT_S = 6 * 3600     # a first run over a big library can take days: say how it's going this often
RETRY_S = (60, 600, 3600, 6 * 3600)  # after a message didn't get through
SHOWN = 5             # titles named in one message
SAME_S = 24 * 3600    # a media server that comes and goes is reported once a day, not each time it goes
DISCORD_MAX, TELEGRAM_MAX, PUSHOVER_MAX = 2000, 4096, 1024


def kind_of(url: str) -> str:
    """What an address is for, from the address itself."""
    parts = urlsplit(url)
    host, path = (parts.hostname or "").lower(), parts.path.rstrip("/")
    if host == "hooks.slack.com":
        return "slack"
    if host == "api.telegram.org":
        return "telegram"
    if host == "api.pushover.net":
        return "pushover"
    if path.endswith("/message") and "token" in parse_qs(parts.query):
        return "gotify"
    if re.search(r"/notify/[^/]+$", path):
        return "apprise"
    if (host == "discord.com" or host.endswith(".discord.com") or host == "discordapp.com") and "/api/webhooks/" in url:
        return "discord"
    return "ntfy" if host.startswith("ntfy.") else "json"


def check_url(url: str) -> str:
    url = str(url or "").strip()
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises on a bad port
    except ValueError:
        parts = None
    if parts is None or parts.scheme not in ("http", "https") or not parts.hostname or re.search(r"\s|[\x00-\x1f]", url):
        raise ValueError("The address should start with https:// (or http:// for one at home).")
    if len(url) > 2000:
        raise ValueError("That address is too long.")
    if not usable(url):
        raise ValueError("That address has a typo in it. Copy it again.")
    return url


def _key(value, what: str) -> str:
    try:
        key = pasted(value)
    except ValueError:
        key = ""
    if not key or len(key) > 300 or re.search(r"[/?#]", key):
        raise ValueError(f"Paste {what}.")
    return key


def address(kind: str, url: str = "", token: str = "", to: str = "") -> str:
    """The one address to keep, out of what each service's own page gives you. ValueError says what is missing."""
    if kind == "pushover":
        return PUSHOVER + "?" + urlencode({"token": _key(token, "the API token of your Pushover application"),
                                           "user": _key(to, "your Pushover user key")})
    if kind == "telegram":
        bot, chat = _key(token, "the token BotFather gave your bot"), _key(to, "the chat's ID")
        if not re.fullmatch(r"\d+:[\w-]+", bot):
            raise ValueError("That isn't a bot token. BotFather's look like 123456789:AAE…")
        return f"{TELEGRAM}/bot{bot}/sendMessage?" + urlencode({"chat_id": chat})
    url = check_url(url)
    if kind == "gotify" and token:
        parts = urlsplit(url)
        path = re.sub(r"/message$", "", parts.path.rstrip("/"))
        return urlunsplit((parts.scheme, parts.netloc, path + "/message",
                           urlencode({"token": _key(token, "the token of your Gotify application")}), ""))
    if kind == "gotify" and kind_of(url) != "gotify":
        raise ValueError("Paste the token of your Gotify application too (Gotify › Apps).")
    if kind == "ntfy" and token:  # ntfy takes an access token as a password with no user name
        parts = urlsplit(url)
        return urlunsplit(parts._replace(netloc=f":{quote(_key(token, 'the access token'), safe='')}@"
                                                + parts.netloc.rpartition("@")[2]))
    return url


def send(url: str, kind: str, event: str, title: str, text: str, titles: list[str] = (), count: int = 0,
         transport: httpx.BaseTransport | None = None) -> None:
    """One message. Raises httpx.HTTPError when it wasn't taken."""
    with httpx.Client(transport=transport, timeout=15, follow_redirects=False, headers={"User-Agent": "Factrack"}) as c:
        if kind == "discord":  # (a title with @everyone in it must not ring everyone)
            r = c.post(url, json={"username": "Factrack", "content": f"**{title}**\n{text}"[:DISCORD_MAX],
                                  "allowed_mentions": {"parse": []}})
        elif kind == "ntfy":
            r = c.post(url, content=text.encode(), headers={"Title": title.encode("ascii", "replace").decode(),
                                                            "Tags": "warning" if event == "problem" else "clapper"})
        elif kind == "slack":  # (only these three mean something to Slack; <!channel> in a title must not ring everyone)
            plain = [x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") for x in (title, text)]
            r = c.post(url, json={"text": f"*{plain[0]}*\n{plain[1]}"})
        elif kind == "telegram":
            parts = urlsplit(url)
            r = c.post(urlunsplit(parts._replace(query="")), json={
                "chat_id": parse_qs(parts.query).get("chat_id", [""])[0], "text": f"{title}\n{text}"[:TELEGRAM_MAX],
                "link_preview_options": {"is_disabled": True}})
        elif kind == "pushover":
            parts = urlsplit(url)
            r = c.post(urlunsplit(parts._replace(query="")), data={
                **{k: v[0] for k, v in parse_qs(parts.query).items()}, "title": title, "message": text[:PUSHOVER_MAX]})
        elif kind == "gotify":  # (its token goes in a header: an address is written in the logs of every proxy on the way)
            parts = urlsplit(url)
            r = c.post(urlunsplit(parts._replace(query="")), json={"title": title, "message": text,
                                                                   "priority": 7 if event == "problem" else 4},
                       headers={"X-Gotify-Key": parse_qs(parts.query).get("token", [""])[0]})
        elif kind == "apprise":
            r = c.post(url, json={"title": title, "body": text, "type": "warning" if event == "problem" else "info"})
        else:
            r = c.post(url, json={"event": event, "title": title, "message": text, "count": count or len(titles),
                                  "titles": list(titles)[:50]})
        if r.is_redirect:
            raise httpx.HTTPStatusError(f"The address answered {r.status_code}, a redirect", request=r.request, response=r)
        if kind == "apprise" and r.status_code == 204:  # nobody was told, and it isn't an error to Apprise
            raise httpx.HTTPStatusError("Apprise has nothing saved under that key", request=r.request, response=r)
        r.raise_for_status()


def _named(titles: list[str]) -> str:
    more = len(titles) - SHOWN
    return ", ".join(titles[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _identity(label: str, key: str) -> tuple[str, str]:
    # A corrected title can have a new label. Only fall back to the label for unkeyed messages.
    return ("" if key else label, key)


class Notifier:
    def __init__(self, store, idle, transport: httpx.BaseTransport | None = None, clock=time.monotonic):
        self.store, self.idle, self.transport, self.clock = store, idle, transport, clock
        self._lock = threading.Lock()
        self._destination = None
        self._waiting: dict[str, dict[tuple[str, str], tuple[str, str]]] = {"facts": {}, "review": {}, "problem": {}}
        self._first = self._last = 0.0
        self._thread: threading.Thread | None = None
        self._sources: dict[str, tuple[str, bool]] = {}  # source -> current error, already reported
        self._said: dict[str, tuple[str, float]] = {}  # source -> what was last reported about it, and when
        self._sending: dict[int, dict] = {}  # a title may recover before an HTTP failure returns
        self._unsent: list[tuple] = []  # due time, tries, message, source and affected titles

    def reset(self) -> None:
        """A different library or a restored configuration starts with no old alerts."""
        with self._lock:
            self._destination = None
            self._sync()

    def _sync(self) -> tuple:
        """With the lock held. Never forward pending titles to a different destination."""
        with self.store._lock:
            s = self.store.settings
            current = (s.notify_url, s.notify_kind, self.store.notify_revision)
        if self._destination != current:
            self._destination = current
            self._waiting = {k: {} for k in self._waiting}
            self._unsent.clear()
            self._sources.clear()
            self._said.clear()
        return self._destination

    def wanted(self, event: str) -> bool:
        s = self.store.settings
        return bool(s.notify_url) and (s.notify_problems if event == "problem" else s.notify_facts)

    def _discard(self, item) -> None:
        for rows in self._waiting.values():
            rows.pop(item, None)
        for rows in self._sending.values():
            rows.pop(item, None)
        for _, _, _, _, rows in self._unsent:
            if rows:
                rows.pop(item, None)

    def forget(self, label: str, key: str) -> None:
        with self._lock:
            self._discard(_identity(label, key))

    def title(self, label: str, before: str | None, after: str | None, message: str = "", key: str = "") -> None:
        """Coalesce changes for a title without merging distinct library items with the same name."""
        if before == after:
            return
        event = {"ready": "facts", "review": "review", "error": "problem"}.get(after or "")
        with self._lock:
            self._sync()
            item = _identity(label, key)
            was_empty = not any(self._waiting.values())
            self._discard(item)
            if not event or (event == "facts" and before == "empty") or not self.wanted(event):
                return
            now = self.clock()
            if was_empty:
                self._first = now
            self._last = now
            self._waiting[event][item] = (label, message)
            self._wake()

    def _run(self) -> None:
        while True:
            time.sleep(5)
            with self._lock:
                if not any(self._waiting.values()) and not self._unsent:
                    self._thread = None
                    return
            self.tick()
            self.retry()

    def _wake(self) -> None:
        """(with the lock held)"""
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, daemon=True, name="notify")
            self._thread.start()

    def retry(self) -> None:
        """Messages that didn't get through: the internet was down for a while, or Discord asked to slow down."""
        with self._lock:
            destination = self._sync()
            now = self.clock()
            due = [u for u in self._unsent if u[0] <= now]
            self._unsent = [u for u in self._unsent if u[0] > now]
            self._sending.update((id(rows), rows) for _, _, _, _, rows in due if rows is not None)
        for _, tries, args, source, rows in due:
            self._send(*args, tries=tries, destination=destination, source=source, rows=rows)

    def tick(self) -> None:
        """Send what's waiting once the queue has gone quiet, or it has waited long enough."""
        with self._lock:
            destination = self._sync()
            now = self.clock()
            if not any(self._waiting.values()) or not (
                    (self.idle() and now - self._last >= QUIET_S) or now - self._first >= WAIT_S):
                return
            waiting = [(event, rows) for event, rows in self._waiting.items() if rows]
            self._waiting = {k: {} for k in self._waiting}
            # Keep every batch reachable by forget() while an earlier post blocks.
            self._sending.update((id(rows), rows) for _, rows in waiting)
        for event, rows in waiting:
            self._send(event, "", "", destination=destination, rows=rows)

    @staticmethod
    def _batch(event, rows):
        titles, n = [label for label, _ in rows.values()], len(rows)
        if event == "facts":
            head, text = ("Facts are ready" if n == 1 else f"Facts are ready for {n} titles"), _named(titles)
        elif event == "review":
            head = "New facts are waiting for your review"
            text = f"{_named(titles)}. Open the title in Factrack to check them."
        else:
            head = "A title needs a look" if n == 1 else f"{n} titles need a look"
            text = f"{_named(titles)}. {next(iter(rows.values()))[1]}"
        return head, text, titles

    def sources(self, errors: dict[str, str]) -> None:
        """Report a source after two failed looks, at most once a day for the same trouble."""
        pending = []
        with self._lock:
            destination = self._sync()
            for source in list(self._sources):
                if source not in errors:
                    del self._sources[source]
            self._unsent = [u for u in self._unsent if u[3] is None or errors.get(u[3]) == u[2][2]]
            for source, why in errors.items():
                previous, told = self._sources.get(source, (None, False))
                if previous != why:
                    self._sources[source] = (why, False)
                    continue
                before, at = self._said.get(source, ("", 0.0))
                if (not told and (why != before or self.clock() - at >= SAME_S)
                        and self.wanted("problem")):
                    told, self._said[source] = True, (why, self.clock())
                    pending.append((source, why))
                self._sources[source] = why, told
        for source, why in pending:
            self._send("problem", "Factrack can't read your media", why, destination=destination, source=source)

    def _send(self, event: str, head: str, text: str, titles: list[str] = (), tries: int = 0,
              *, destination=None, source=None, rows=None) -> None:
        kind = ""
        try:
            with self._lock:
                current = self._sync()
                if (destination is not None and current is not destination) or not self.wanted(event):
                    return
                if source is not None and self._sources.get(source) != (text, True):
                    return
                if rows is not None:
                    if not rows:
                        return
                    head, text, titles = self._batch(event, rows)
                url, kind, _ = current
                kind = kind or kind_of(url)
            send(url, kind, event, head, text, titles, transport=self.transport)
        except (httpx.HTTPError, ValueError, UnicodeError) as e:
            gone = isinstance(e, httpx.HTTPStatusError) and e.response.status_code < 500 and e.response.status_code != 429
            again = not gone and isinstance(e, httpx.HTTPError) and tries < len(RETRY_S)
            log.warning("Couldn't send a notification: %s%s", trouble(e, kind),  # never the address: whoever has it can post
                        ". Trying again later" if again else "")
            if again:
                with self._lock:
                    if (self._sync() is not current or (source is not None and self._sources.get(source) != (text, True))
                            or (rows is not None and not rows)):
                        return
                    retry = (self.clock() + RETRY_S[tries], tries + 1, (event, head, text, titles), source, rows)
                    self._unsent = [*self._unsent, retry][-20:]
                    self._wake()
        finally:
            if rows is not None:
                with self._lock:
                    self._sending.pop(id(rows), None)


# What a refusal means where the service has its own way of saying it
_REFUSED = {("telegram", 400): "Telegram doesn't know that chat. Send your bot a message first, then check the chat's ID",
            ("telegram", 403): "your bot isn't allowed to write there. Send it a message first, or add it to the group",
            ("pushover", 400): "Pushover doesn't know that token or user key",
            ("ntfy", 401): "that topic needs an access token, or the one given isn't right",
            ("ntfy", 403): "that topic needs an access token, or the one given may not write there",
            ("gotify", 401): "Gotify doesn't know that token. Use one from Apps, not from Clients",
            ("gotify", 403): "that token may not send messages. Use one from Apps, not from Clients",
            ("apprise", 204): "Apprise has nothing saved under that key",
            ("apprise", 404): "Apprise has nothing saved under that key",
            ("apprise", 424): "Apprise couldn't pass it on to one of its services"}


def trouble(e: Exception, kind: str = "") -> str:
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if (kind, code) in _REFUSED:
            return _REFUSED[kind, code]
        return ("the address no longer works, copy it again" if code in (401, 403, 404, 410) else
                "too many messages just now" if code == 429 else f"it answered with an error ({code})")
    return no_answer(e)
