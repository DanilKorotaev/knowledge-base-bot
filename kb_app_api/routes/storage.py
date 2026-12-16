"""Storage bindings, instance providers, and admin OAuth settings."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from config import config
from kb_app_api.deps import get_api_user, require_admin
from kb_app_api.errors import APIError
from kb_app_api.storage.bindings import public_binding
from kb_app_api.storage.provider_settings import (
    load_yandex_disk_settings,
    save_yandex_disk_settings,
)
from utils.db_helpers import get_db

router = APIRouter(prefix="/storage", tags=["storage"])
admin_router = APIRouter(prefix="/admin/storage", tags=["admin-storage"])


class YandexDiskSettingsBody(BaseModel):
    enabled: bool
    client_id: str = ""
    redirect_uri: str = ""
    client_secret: str | None = Field(default=None, max_length=256)


async def instance_storage_providers() -> dict[str, dict[str, bool]]:
    """Providers the instance can offer. Secrets are not included."""
    nextcloud_configured = bool((getattr(config, "NEXTCLOUD_URL", None) or "").strip())
    yandex = await load_yandex_disk_settings()
    return {
        "nextcloud": {"enabled": nextcloud_configured},
        "yandex_disk": {"enabled": yandex.ready()},
    }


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
    return await instance_storage_providers()


@router.post("/bindings/yandex/oauth/start")
async def yandex_oauth_start(
    _user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, Any]:
    """Gate for the later OAuth flow. Connect itself is not implemented here."""
    settings = await load_yandex_disk_settings()
    if not settings.ready():
        raise APIError(
            "yandex_disk_disabled",
            "Яндекс.Диск на этом сервере не настроен",
            status_code=503,
        )
    raise APIError(
        "not_implemented",
        "Подключение Яндекс.Диска ещё не включено",
        status_code=501,
    )


@admin_router.get("/providers/yandex_disk")
async def get_yandex_disk_provider(
    _: Annotated[dict[str, Any], Depends(require_admin)],
) -> dict[str, Any]:
    settings = await load_yandex_disk_settings()
    return settings.public()


@admin_router.put("/providers/yandex_disk")
async def put_yandex_disk_provider(
    body: YandexDiskSettingsBody,
    _: Annotated[dict[str, Any], Depends(require_admin)],
) -> dict[str, Any]:
    try:
        stored = await save_yandex_disk_settings(
            enabled=body.enabled,
            client_id=body.client_id,
            redirect_uri=body.redirect_uri,
            client_secret=body.client_secret,
        )
    except ValueError as exc:
        code = str(exc)
        if code == "incomplete":
            message = "Чтобы включить Яндекс.Диск, нужны client id, secret и redirect URI"
        elif code == "client_secret":
            message = "Некорректный client secret"
        elif code == "redirect_uri":
            message = "Redirect URI должен быть https (или http://localhost)"
        else:
            message = "Некорректный client id"
        raise APIError("validation_error", message) from exc
    return stored.public()
