"""StorageAdapter and the Nextcloud implementation.

Sync still talks to ``NextCloudService``. The adapter is the seam later
providers plug into; this module only knows Nextcloud.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Protocol

from kb_app_api.storage.bindings import (
    PROVIDER_NEXTCLOUD,
    user_with_binding,
)

logger = logging.getLogger(__name__)


class StorageAdapter(Protocol):
    provider: str

    @property
    def enabled(self) -> bool: ...

    def capabilities(self) -> dict[str, bool]: ...

    async def list_dir(self, path: str = "") -> list[dict[str, Any]]: ...

    async def download(self, remote_path: str, local_path: Path) -> bool: ...

    async def upload(self, local_path: Path, remote_path: str) -> bool: ...

    async def delete(self, remote_path: str) -> bool: ...

    async def move(self, src: str, dst: str) -> bool: ...

    async def folder_picker(self, path: str = "") -> list[dict[str, Any]]: ...


class NextcloudAdapter:
    provider = PROVIDER_NEXTCLOUD

    def __init__(self, service: Any, binding: dict[str, Any]):
        self.service = service
        self.binding = binding

    @classmethod
    def from_user(
        cls,
        user: dict[str, Any],
        binding: dict[str, Any],
    ) -> "NextcloudAdapter":
        from services.nextcloud_service import NextCloudService

        status = (binding.get("status") or "").strip()
        if status != "active":
            return cls(service=None, binding=binding)
        service = NextCloudService.for_user(user_with_binding(user, binding))
        return cls(service=service, binding=binding)

    @property
    def enabled(self) -> bool:
        return self.service is not None and bool(getattr(self.service, "enabled", False))

    def capabilities(self) -> dict[str, bool]:
        return {
            "list_dir": True,
            "download": True,
            "upload": True,
            "delete": True,
            "move": True,
            "folder_picker": True,
        }

    async def list_dir(self, path: str = "") -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        return await self.service.list_files(path, recursive=False)

    async def download(self, remote_path: str, local_path: Path) -> bool:
        if not self.enabled:
            return False
        return await self.service.download_file(remote_path, local_path)

    async def upload(self, local_path: Path, remote_path: str) -> bool:
        if not self.enabled:
            return False
        return await self.service.upload_file(local_path, remote_path)

    async def delete(self, remote_path: str) -> bool:
        if not self.enabled:
            return False
        return await self.service.delete_file(remote_path)

    async def move(self, src: str, dst: str) -> bool:
        if not self.enabled:
            return False
        destination = self.service._get_webdav_url(dst)
        try:
            self.service._make_request(
                "MOVE",
                src,
                headers={"Destination": destination, "Overwrite": "T"},
            )
            return True
        except Exception:
            logger.exception("Nextcloud move failed for %s", src)
            return False

    async def folder_picker(self, path: str = "") -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        return await self.service.list_child_directories(path)


def adapter_for_binding(user: dict[str, Any], binding: dict[str, Any]) -> NextcloudAdapter:
    provider = (binding.get("provider") or "").strip()
    if provider != PROVIDER_NEXTCLOUD:
        raise ValueError(f"unsupported storage provider: {provider or 'empty'}")
    return NextcloudAdapter.from_user(user, binding)
