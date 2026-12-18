from __future__ import annotations

from typing import Any

import aiohttp


class HttpService:
    """Centralized HTTP request service using aiohttp session."""

    def __init__(self, session: aiohttp.ClientSession | None = None, timeout: float = 15.0):
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        return self._session

    async def get_json(self, url: str, **kwargs) -> Any:
        session = await self.get_session()
        async with session.get(url, **kwargs) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
