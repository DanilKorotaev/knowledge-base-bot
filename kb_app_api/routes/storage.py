"""Storage bindings, instance providers, and admin OAuth settings."""
from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from config import config
from kb_app_api.deps import get_api_user, require_admin
from kb_app_api.errors import APIError
from kb_app_api.storage.binding_store import (
    PROVIDER_YANDEX_DISK,
    delete_yandex_binding,
    get_binding_for_user,
    set_binding_folder,
)
from kb_app_api.storage.bindings import public_binding
from kb_app_api.storage.provider_settings import (
    KEEP_STORED,
    load_yandex_disk_settings,
    save_yandex_disk_settings,
)
from kb_app_api.storage.yandex_disk import (
    YandexDiskError,
    create_folder,
    list_folders,
    normalize_disk_path,
    sync_folder,
)
from kb_app_api.storage.yandex_oauth import YandexAuthError, complete_oauth, start_oauth
from kb_app_api.vault_paths import absolute_vault_root
from utils.db_helpers import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/storage", tags=["storage"])
admin_router = APIRouter(prefix="/admin/storage", tags=["admin-storage"])


class YandexDiskSettingsBody(BaseModel):
    enabled: bool
    client_id: str = ""
    redirect_uri: str = ""
    client_secret: str | None = Field(default=None, max_length=256)
    max_files: int | None = None
    max_bytes: int | None = None


class YandexCallbackBody(BaseModel):
    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=8, max_length=256)


class PatchBindingBody(BaseModel):
    remote_root: str = Field(min_length=1, max_length=1024)


class CreateYandexFolderBody(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    parent: str = "/"
    select: bool = True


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
    user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, str]:
    return await start_oauth(int(user["id"]))


@router.get("/bindings/yandex/oauth/callback")
async def yandex_oauth_callback_browser(code: str = "", state: str = "", error: str = "") -> RedirectResponse:
    """Yandex sends the browser here. The registered redirect is this URL."""
    if error or not code or not state:
        return RedirectResponse(url="/app/?yandex=denied", status_code=302)
    try:
        await complete_oauth(code, state)
    except (APIError, YandexAuthError):
        logger.info("yandex oauth browser callback failed")
        return RedirectResponse(url="/app/?yandex=error", status_code=302)
    return RedirectResponse(url="/app/?yandex=connected", status_code=302)


@router.post("/bindings/yandex/oauth/callback")
async def yandex_oauth_callback(
    body: YandexCallbackBody,
    user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, Any]:
    try:
        binding = await complete_oauth(body.code, body.state, expected_user_id=int(user["id"]))
    except YandexAuthError as exc:
        raise APIError("yandex_oauth_failed", "Яндекс не выдал доступ", status_code=400) from exc
    return {"binding": public_binding(binding)}


async def _yandex_binding(user_id: int, binding_id: int) -> dict[str, Any]:
    binding = await get_binding_for_user(user_id, binding_id)
    if not binding or binding.get("provider") != PROVIDER_YANDEX_DISK:
        raise APIError("not_found", "Подключение Яндекс.Диска не найдено", status_code=404)
    if binding.get("status") == "needs_reauth":
        raise APIError(
            "yandex_reauth",
            "Нужно заново разрешить доступ к Яндекс.Диску",
            status_code=401,
        )
    return binding


@router.get("/bindings/{binding_id}/folders")
async def yandex_folders(
    binding_id: int,
    user: Annotated[dict[str, Any], Depends(get_api_user)],
    path: str = "/",
) -> dict[str, Any]:
    binding = await _yandex_binding(int(user["id"]), binding_id)
    try:
        folders = await list_folders(binding, path)
    except APIError:
        raise
    except Exception as exc:
        logger.info("yandex folder list failed binding_id=%s", binding_id)
        raise APIError("yandex_disk_error", "Не удалось прочитать папки на Диске", status_code=502) from exc
    return {"path": normalize_disk_path(path), "folders": folders}


def _yandex_local_dir(user: dict[str, Any]) -> Path:
    """The Yandex mirror inside this user's vault, never a path outside it."""
    vault = Path(str(user.get("vault_root_absolute") or absolute_vault_root(user))).resolve()
    local = (vault / "workspaces" / "yandex-disk").resolve()
    if vault != local and vault not in local.parents:
        raise APIError("validation_error", "Некорректный путь локальной копии")
    return local


@router.post("/bindings/{binding_id}/folders")
async def create_yandex_folder(
    binding_id: int,
    body: CreateYandexFolderBody,
    user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, Any]:
    binding = await _yandex_binding(int(user["id"]), binding_id)
    parent = normalize_disk_path(body.parent)
    try:
        created = await create_folder(binding, parent, body.name)
    except APIError:
        raise
    except YandexDiskError as exc:
        logger.info("yandex mkdir failed binding_id=%s status=%s", binding_id, exc.status)
        raise APIError("yandex_disk_error", "Не удалось создать папку на Диске", status_code=502) from exc
    except Exception as exc:
        logger.info("yandex mkdir failed binding_id=%s", binding_id)
        raise APIError("yandex_disk_error", "Не удалось создать папку на Диске", status_code=502) from exc
    updated = binding
    if body.select:
        stored = await set_binding_folder(int(user["id"]), binding_id, created)
        if stored:
            updated = stored
    try:
        folders = await list_folders(updated, parent)
    except Exception as exc:
        logger.info("yandex folder list after mkdir failed binding_id=%s", binding_id)
        raise APIError("yandex_disk_error", "Папка создана, но список не прочитался", status_code=502) from exc
    return {
        "path": parent,
        "created": created,
        "folders": folders,
        "binding": public_binding(updated),
    }


@router.delete("/bindings/{binding_id}")
async def delete_binding(
    binding_id: int,
    user: Annotated[dict[str, Any], Depends(get_api_user)],
    delete_local: bool = False,
) -> dict[str, bool]:
    removed = await delete_yandex_binding(int(user["id"]), binding_id)
    if not removed:
        raise APIError("not_found", "Подключение Яндекс.Диска не найдено", status_code=404)
    if delete_local:
        local = _yandex_local_dir(user)
        if local.is_symlink():
            local.unlink()
        elif local.is_dir():
            shutil.rmtree(local)
    return {"deleted": True}


@router.patch("/bindings/{binding_id}")
async def patch_binding(
    binding_id: int,
    body: PatchBindingBody,
    user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, Any]:
    await _yandex_binding(int(user["id"]), binding_id)
    remote_root = normalize_disk_path(body.remote_root)
    updated = await set_binding_folder(int(user["id"]), binding_id, remote_root)
    if not updated:
        raise APIError("not_found", "Подключение Яндекс.Диска не найдено", status_code=404)
    return {"binding": public_binding(updated)}


@router.post("/bindings/{binding_id}/sync")
async def sync_binding(
    binding_id: int,
    user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, Any]:
    binding = await _yandex_binding(int(user["id"]), binding_id)
    vault = Path(str(user.get("vault_root_absolute") or absolute_vault_root(user)))
    local_dir = vault / "workspaces" / "yandex-disk"
    try:
        result = await sync_folder(binding, local_dir)
    except APIError:
        raise
    except Exception as exc:
        logger.info("yandex sync failed binding_id=%s", binding_id)
        raise APIError("yandex_disk_error", "Не удалось скачать папку с Диска", status_code=502) from exc
    result["local_subdir"] = "workspaces/yandex-disk"
    return result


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
        present = body.model_fields_set
        stored = await save_yandex_disk_settings(
            enabled=body.enabled,
            client_id=body.client_id,
            redirect_uri=body.redirect_uri,
            client_secret=body.client_secret,
            max_files=body.max_files if "max_files" in present else KEEP_STORED,
            max_bytes=body.max_bytes if "max_bytes" in present else KEEP_STORED,
        )
    except ValueError as exc:
        code = str(exc)
        if code == "incomplete":
            message = "Чтобы включить Яндекс.Диск, нужны client id, secret и redirect URI"
        elif code == "limit":
            message = "Квота должна быть целым положительным числом или пустой"
        elif code == "client_secret":
            message = "Некорректный client secret"
        elif code == "redirect_uri":
            message = "Redirect URI должен быть https (или http://localhost)"
        else:
            message = "Некорректный client id"
        raise APIError("validation_error", message) from exc
    return stored.public()
