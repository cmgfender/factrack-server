"""Ephemeral playback timing for a paired phone's Live Activity. No notes or library metadata leave here."""

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx


_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"{_LABEL}\.{_LABEL}\.workers\.dev")


@dataclass
class _Clock:
    host: str
    channel: str
    key: str
    session: str
    library: str
    item: str
    player: str
    expires: float
    missing: float | None = None
    sent: dict | None = None
    sent_at: float = 0
    pending: tuple | None = None
    retry_at: float = 0
    failures: int = 0

    def sample(self, rows, now):
        if now >= self.expires:
            return {"stopped": True}
        same = [s for s in rows if s["library"] == self.library and s["item"] == self.item
                and (s.get("player") or {}).get("id", "") == self.player]
        current = next((s for s in same if s["id"] == self.session), None)
        if not current and self.player and len(same) == 1:
            current = same[0]  # A seek may restart the same stream on this player.
            self.session = current["id"]
        if not current:
            if self.missing is None:
                self.missing = now
            if now - self.missing >= 8:
                return {"stopped": True}
            last = self.sent or {}
            return {"playing": False, "positionMs": last.get("positionMs", 0), "rate": last.get("rate", 1)}
        self.missing = None
        return {"playing": current["state"] == "playing", "positionMs": max(0, current["position_ms"]),
                "rate": current.get("rate") or 1}

    def due(self, body, now):
        if not self.sent or body.get("stopped") or now - self.sent_at >= 300:
            return True
        if any(body[k] != self.sent[k] for k in ("playing", "rate")):
            return True
        expected = self.sent["positionMs"]
        if self.sent["playing"]:
            expected += (now - self.sent_at) * 1000 * self.sent["rate"]
        return abs(body["positionMs"] - expected) > 1500


class LiveClocks:
    """One clock per approved phone. No polling or network connections until a phone opts in."""

    def __init__(self, transport=None, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._subscriptions: dict[str, _Clock] = {}
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="live-clock")
        self._transport = transport
        self._closed = False

    def register(self, device, body, sessions):
        host, channel, key = (body.get(k) for k in ("host", "channel", "clockKey"))
        if not (all(isinstance(x, str) for x in (host, channel, key)) and _HOST.fullmatch(host)
                and re.fullmatch("[a-f0-9]{32}", channel) and re.fullmatch("[a-f0-9]{64}", key)):
            raise ValueError("Invalid Live Activity destination.")
        row = next((s for s in sessions if s["mine"] and s["id"] == body.get("session")
                    and s["library"] == body.get("library") and s["item"] == body.get("item")), None)
        if not row:
            raise ValueError("This player is no longer available to the phone.")
        with self._lock:
            if self._closed:
                raise ValueError("The server is shutting down.")
            self._subscriptions[device["id"]] = _Clock(
                host, channel, key, row["id"], row["library"], row["item"],
                (row.get("player") or {}).get("id") or "", self.clock() + 8 * 3600)

    def remove(self, device, channel):
        with self._lock:
            sub = self._subscriptions.get(device["id"])
            if sub and sub.channel == channel:
                del self._subscriptions[device["id"]]

    def watching(self):
        with self._lock:
            return bool(self._subscriptions)

    def _post(self, sub, body):
        try:
            with httpx.Client(timeout=4, transport=self._transport, follow_redirects=False) as client:
                return client.post(f"https://{sub.host}/v1/{sub.channel}/clock", json=body,
                                   headers={"Authorization": "Bearer " + sub.key}).status_code
        except httpx.HTTPError:
            return 503

    def tick(self, watcher, devices):
        if not self.watching():
            return
        now = self.clock()
        scopes = {d["id"]: d["follow"] for d in devices.listing()}
        with self._lock:
            subs = list(self._subscriptions.items())
        for device_id, sub in subs:
            # Never use an unfiltered answer. A revoked phone gets only an end event.
            allowed = device_id in scopes and watcher is not None
            rows = (watcher.clock_sessions(scopes[device_id])
                    if allowed and not watcher.error else [])
            with self._lock:
                if self._subscriptions.get(device_id) is not sub:
                    continue
                if sub.pending:
                    future, body, at = sub.pending
                    if not future.done():
                        continue
                    sub.pending = None
                    status = future.result()
                    if 200 <= status < 300:
                        if body.get("stopped"):
                            del self._subscriptions[device_id]
                            continue
                        sub.sent, sub.sent_at, sub.failures = body, at, 0
                    elif (400 <= status < 500 and status != 429) or sub.failures >= 4:
                        del self._subscriptions[device_id]
                        continue
                    else:
                        sub.failures += 1
                        sub.retry_at = now + 2 ** sub.failures
                body = sub.sample(rows, now) if allowed else {"stopped": True}
                if now >= sub.retry_at and sub.due(body, now):
                    sub.pending = self._pool.submit(self._post, sub, body), body, now

    def flush(self, timeout=10):
        with self._lock:
            futures = [s.pending[0] for s in self._subscriptions.values() if s.pending]
        for future in futures:
            future.result(timeout=timeout)

    def close(self):
        with self._lock:
            self._closed = True
            self._subscriptions.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)
