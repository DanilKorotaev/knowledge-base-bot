"""Read-only storage bindings and which providers this instance has configured."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from config import config
from kb_app_api.deps import get_api_user
from kb_app_api.storage.bindings import public_binding
from utils.db_helpers import get_db

router = APIRouter(prefix="/storage", tags=["storage"])


def instance_storage_providers() -> dict[str, dict[str, bool]]:
    """Providers the instance can offer. Secrets are not included."""
    nextcloud_configured = bool((getattr(config, "NEXTCLOUD_URL", None) or "").strip())
    return {"nextcloud": {"enabled": nextcloud_configured}}


@router.get("/bindings")
async def list_storage_bindings(
    user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, Any]:
    db = await get_db()
    rows = await db.list_storage_bindings(int(user["id"]))
    return {"bindings": [public_binding(row) for row in rows]}


@router.get("/providers")
async def list_storage_providers(
    _user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, dict[str, bool]]:
    return instance_storage_providers()
