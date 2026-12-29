"""The few calls to a Factrack server this integration makes (its README lists them all)."""
from __future__ import annotations

from typing import Any

import aiohttp


class CannotConnect(Exception):
    """Nothing that answers like a Factrack server is at the address."""


class NotPaired(Exception):
    """The server no longer knows this device: it was removed in Factrack's Settings."""


class Factrack:
    def __init__(self, session: aiohttp.ClientSession, url: str, token: str | None = None) -> None:
        self.session, self.url, self.token = session, url.rstrip("/"), token

    async def _ask(self, method: str, path: str, paired: bool = False, **more: Any) -> Any:
        headers = {"Authorization": f"Bearer {self.token}"} if paired and self.token else {}
        address = path if path.startswith("http") else self.url + path
        try:
            async with self.session.request(method, address, headers=headers, timeout=aiohttp.ClientTimeout(total=15),
                                            **more) as r:
                if r.status == 401 and paired:
                    raise NotPaired
                if r.status == 404 and paired:
                    return None  # media folders have no players to follow
                r.raise_for_status()
                return await r.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise CannotConnect(str(e) or type(e).__name__) from e

    async def about(self) -> dict:
        """What the server offers. Raises CannotConnect when it isn't a Factrack server."""
        got = await self._ask("GET", "/.well-known/factrack")
        if not isinstance(got, dict) or "factrack" not in got:
            raise CannotConnect("not a Factrack server")
        return got

    async def status(self) -> dict:
        got = await self._ask("GET", "/api/v1/status")
        if not isinstance(got, dict):
            raise CannotConnect("no status")
        return got

    async def pair(self, name: str) -> dict:
        return await self._ask("POST", "/api/v1/pair", json={"name": name})

    async def paired(self, request: str) -> dict:
        return await self._ask("GET", f"/api/v1/pair/{request}")

    async def now_playing(self) -> dict | None:
        return await self._ask("GET", "/api/v1/now-playing", paired=True)

    async def notes(self, notes_url: str) -> list[dict]:
        got = await self._ask("GET", notes_url)
        notes = got.get("notes") if isinstance(got, dict) else None
        return [n for n in notes if isinstance(n, dict)] if isinstance(notes, list) else []
