"""HTTP helper for Yandex OAuth and Disk. Tests replace ``request``."""
from __future__ import annotations

import httpx

async def request(method: str, url: str, **kwargs: object) -> httpx.Response:
    async with httpx.AsyncClient(timeout=30.0) as client:
        return await client.request(method, url, **kwargs)
