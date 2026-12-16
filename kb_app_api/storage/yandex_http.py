"""HTTP helper for Yandex OAuth and Disk. Tests replace ``request``."""
from __future__ import annotations

from pathlib import Path

import httpx


async def request(method: str, url: str, **kwargs: object) -> httpx.Response:
    write_to = kwargs.pop("write_to", None)
    timeout = kwargs.pop("timeout", 30.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        if write_to is None:
            return await client.request(method, url, **kwargs)
        path = Path(str(write_to))
        path.parent.mkdir(parents=True, exist_ok=True)
        async with client.stream(method, url, **kwargs) as response:
            if response.status_code < 400:
                with path.open("wb") as handle:
                    async for chunk in response.aiter_bytes(1024 * 1024):
                        handle.write(chunk)
            else:
                await response.aread()
            return response
