"""Factrack for Home Assistant: your server's counts, and the fact on screen for whatever is playing."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import Factrack
from .const import CONF_TOKEN
from .coordinator import PlayingCoordinator, StatusCoordinator

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


@dataclass
class Data:
    api: Factrack
    status: StatusCoordinator
    playing: PlayingCoordinator | None


type FactrackEntry = ConfigEntry[Data]


async def async_setup_entry(hass: HomeAssistant, entry: FactrackEntry) -> bool:
    api = Factrack(async_get_clientsession(hass), entry.data[CONF_URL], entry.data.get(CONF_TOKEN))
    status = StatusCoordinator(hass, entry, api)
    await status.async_config_entry_first_refresh()
    playing = None
    if api.token:
        playing = PlayingCoordinator(hass, entry, api)
        await playing.async_config_entry_first_refresh()
    entry.runtime_data = Data(api, status, playing)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FactrackEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
