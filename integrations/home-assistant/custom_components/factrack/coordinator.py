"""Reads the server: its counts once a minute, and what is playing every few seconds once paired."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import facts
from .api import CannotConnect, Factrack, NotPaired
from .const import DOMAIN, EVENT_FACT, PLAYING_EVERY_S, STATUS_EVERY_S

_LOGGER = logging.getLogger(__name__)
STALE_MS = 30_000  # a player that has said nothing for this long may have stopped: show no fact (as the server does)


class StatusCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: Factrack) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} status",
                         update_interval=timedelta(seconds=STATUS_EVERY_S))
        self.api = api

    async def _async_update_data(self) -> dict:
        try:
            return await self.api.status()
        except CannotConnect as e:
            raise UpdateFailed(f"Factrack doesn't answer: {e}") from e


@dataclass
class Playing:
    session: dict | None = None
    notes: list[dict] = field(default_factory=list)
    at: float = 0.0  # time.monotonic() when the session was read

    def position_ms(self) -> int | None:
        return facts.position(self.session, time.monotonic() - self.at) if self.session else None

    def fact(self) -> dict | None:
        s = self.session
        if not s or s.get("state") != "playing" or (s.get("age_ms") or 0) + (time.monotonic() - self.at) * 1000 > STALE_MS:
            return None
        return facts.on_screen(self.notes, self.position_ms())


class PlayingCoordinator(DataUpdateCoordinator[Playing]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: Factrack) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} now playing",
                         update_interval=timedelta(seconds=PLAYING_EVERY_S))
        self.api = api
        self._notes: tuple[str, list[dict], float] = ("", [], 0.0)
        self._timer: CALLBACK_TYPE | None = None
        self._said: str | None = None

    async def _async_update_data(self) -> Playing:
        try:
            got = await self.api.now_playing()
        except NotPaired as e:
            raise ConfigEntryAuthFailed("Removed in Factrack's Settings: pair again") from e
        except CannotConnect as e:
            raise UpdateFailed(f"Factrack doesn't answer: {e}") from e
        session = facts.pick((got or {}).get("sessions") or [])
        notes: list[dict] = []
        if session and isinstance(session.get("notes_url"), str):
            url, kept, when = self._notes
            # (asked again every ten minutes: new facts reach a film that is already playing)
            if url != session["notes_url"] or time.monotonic() - when > 600:
                try:
                    kept = await self.api.notes(session["notes_url"])
                except CannotConnect:
                    kept = kept if url == session["notes_url"] else []  # no facts for it, or not just now
                self._notes = (session["notes_url"], kept, time.monotonic())
            notes = self._notes[1]
        now = Playing(session, notes, time.monotonic())
        self._watch(now)
        return now

    @callback
    def _watch(self, now: Playing) -> None:
        """Wake the sensors at the moment a fact comes or goes, not at the next look."""
        if self._timer:
            self._timer()
            self._timer = None
        self._announce(now)
        if not now.session or now.session.get("state") != "playing":
            return
        wait = facts.next_change_ms(now.notes, now.position_ms())
        rate = now.session.get("rate") or 1.0
        if wait is not None and wait / rate < PLAYING_EVERY_S * 1000:
            self._timer = async_call_later(self.hass, wait / rate / 1000 + 0.05, self._changed)

    @callback
    def _changed(self, _now) -> None:
        self._timer = None
        if self.data:
            self._watch(self.data)
            self.async_update_listeners()

    @callback
    def _announce(self, now: Playing) -> None:
        fact = now.fact()
        fact_id = fact.get("id") if fact else None
        if fact and fact_id != self._said:
            s = now.session or {}
            self.hass.bus.async_fire(EVENT_FACT, {
                "text": fact.get("text"), "category": fact.get("category"), "title": s.get("title"),
                "player": (s.get("player") or {}).get("name"), "duration_ms": fact.get("duration_ms")})
        self._said = fact_id

    async def async_shutdown(self) -> None:
        if self._timer:
            self._timer()
            self._timer = None
        await super().async_shutdown()
