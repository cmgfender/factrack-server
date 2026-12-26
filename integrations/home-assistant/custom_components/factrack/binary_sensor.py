from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import FactrackEntry
from .entity import FactrackEntity


async def async_setup_entry(hass: HomeAssistant, entry: FactrackEntry, add: AddConfigEntryEntitiesCallback) -> None:
    add([MediaServer(entry.runtime_data.status, entry, "media_server")])


class MediaServer(FactrackEntity, BinarySensorEntity):
    """On while Factrack can read Plex, Jellyfin, Emby or the media folders."""
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def is_on(self) -> bool | None:
        ok = self.coordinator.data.get("ok")
        return ok if isinstance(ok, bool) else None

    @property
    def extra_state_attributes(self) -> dict:
        d = self.coordinator.data
        return {"kind": (d.get("media") or {}).get("kind"), "version": d.get("version")}
