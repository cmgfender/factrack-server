"""Setting up: the server's address, then (if you like) the code to approve in Factrack so it may say what plays."""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import CannotConnect, Factrack
from .const import CONF_TOKEN, DOMAIN

CONF_FOLLOW = "follow"


def tidy(url: str) -> str:
    url = url.strip().rstrip("/")
    return url if url.lower().startswith(("http://", "https://")) else "http://" + url


class FactrackFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._url = ""
        self._request: dict | None = None
        self._can_follow = False

    def _api(self) -> Factrack:
        return Factrack(async_get_clientsession(self.hass), self._url)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            self._url = tidy(user_input[CONF_URL])
            try:
                about = await self._api().about()
                await self._api().status()
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(self._url.lower())
                self._abort_if_unique_id_configured()
                self._can_follow = bool(about.get("now_playing"))
                if user_input.get(CONF_FOLLOW) and self._can_follow:
                    return await self.async_step_pair()
                return self.async_create_entry(title="Factrack", data={CONF_URL: self._url})
        return self.async_show_form(step_id="user", errors=errors, data_schema=vol.Schema({
            vol.Required(CONF_URL, default=self._url or "http://"): str, vol.Optional(CONF_FOLLOW, default=True): bool}))

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        try:
            if user_input is not None and self._request:
                got = await self._api().paired(self._request["request"])
                if got.get("state") == "approved" and got.get("token"):
                    data = {CONF_URL: self._url, CONF_TOKEN: got["token"]}
                    if self.source == "reauth":
                        return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
                    return self.async_create_entry(title="Factrack", data=data)
                if got.get("state") == "waiting":
                    errors["base"] = "not_approved"
                else:  # denied or run out: a new code
                    self._request, errors["base"] = None, "code_over"
            if not self._request:
                self._request = await self._api().pair("Home Assistant")
        except CannotConnect:
            if self._request is None:
                return self.async_abort(reason="cannot_pair")
            self._request, errors["base"] = None, "code_over"
            try:
                self._request = await self._api().pair("Home Assistant")
            except CannotConnect:
                return self.async_abort(reason="cannot_pair")
        return self.async_show_form(step_id="pair", errors=errors, data_schema=vol.Schema({}),
                                    description_placeholders={"code": str(self._request.get("code")),
                                                              "settings": self._url + "/settings#phones"})

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        self._url = entry_data[CONF_URL]
        return await self.async_step_pair()
