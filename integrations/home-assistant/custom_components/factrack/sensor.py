"""Counts from the server, and what is playing with the fact on screen."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import FactrackEntry, facts
from .entity import FactrackEntity

# status field -> (icon, shown by default)
COUNTS = {"with_facts": ("mdi:movie-check", True), "facts": ("mdi:lightbulb-on", True), "titles": ("mdi:filmstrip", True),
          "to_review": ("mdi:eye-check", True), "need_subtitles": ("mdi:subtitles-outline", True),
          "failed": ("mdi:alert-circle-outline", True), "in_progress": ("mdi:progress-clock", False),
          "unchecked": ("mdi:robot-outline", False)}
STATE_MAX = 255  # the longest state Home Assistant keeps; the whole fact is in the attribute "text"


async def async_setup_entry(hass: HomeAssistant, entry: FactrackEntry, add: AddConfigEntryEntitiesCallback) -> None:
    data = entry.runtime_data
    entities: list[SensorEntity] = [Count(data.status, entry, key) for key in COUNTS]
    if data.playing:
        entities += [NowPlaying(data.playing, entry, "now_playing"), Fact(data.playing, entry, "fact")]
    add(entities)


class Count(FactrackEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry, key: str) -> None:
        super().__init__(coordinator, entry, key)
        self._key = key
        self._attr_icon, self._attr_entity_registry_enabled_default = COUNTS[key]
        if key in ("in_progress", "unchecked"):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> int | None:
        value = self.coordinator.data.get(self._key)
        return value if type(value) is int else None


class NowPlaying(FactrackEntity, SensorEntity):
    _attr_icon = "mdi:television-play"

    @property
    def native_value(self) -> str | None:
        s = self.coordinator.data.session
        if not s:
            return None
        e = s.get("episode") or {}
        title = s.get("title") or ""
        if e.get("show"):
            title = f"{e['show']}: {title}" if title else e["show"]
        return title[:STATE_MAX] or None

    @property
    def extra_state_attributes(self) -> dict:
        now = self.coordinator.data
        s = now.session
        if not s:
            return {}
        return {"state": s.get("state"), "player": (s.get("player") or {}).get("name"), "facts": len(now.notes),
                "timed_to_this_copy": s.get("fitted"), "title_id": s.get("key")}


class Fact(FactrackEntity, SensorEntity):
    _attr_icon = "mdi:lightbulb-on-outline"

    @property
    def native_value(self) -> str | None:
        fact = self.coordinator.data.fact()
        text = fact.get("text") if fact else None
        if not isinstance(text, str):
            return None
        return text if len(text) <= STATE_MAX else text[:STATE_MAX - 1] + "…"

    @property
    def extra_state_attributes(self) -> dict:
        now = self.coordinator.data
        fact = now.fact()
        if not fact:
            at = now.position_ms()
            nxt = facts.coming(now.notes, at) if at is not None and now.session.get("state") == "playing" else None
            return {"next_in_s": round((nxt["start_ms"] - at) / 1000) if nxt else None}
        sources = list(dict.fromkeys(s["name"] for s in fact.get("sources") or [] if isinstance(s, dict) and s.get("name")))
        return {"text": fact.get("text"), "category": fact.get("category"), "sources": sources,
                "ai_not_checked": fact.get("origin") == "ai" and not fact.get("reviewed"),
                "spoiler": bool(fact.get("spoiler"))}
