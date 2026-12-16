from __future__ import annotations

import base64
import binascii
import json
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from kb_app_api.deps import get_api_user
from kb_app_api.errors import APIError
from kb_app_api.health_paths import (
    resolve_health_file,
    validate_health_file_path,
)
from kb_app_api.vault_paths import kb_base, resolve_kb_root
from utils.db_helpers import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health/sync", tags=["health-sync"])

MAX_FILES_PER_REQUEST = 100
MAX_FILE_BYTES = 10 * 1024 * 1024


class SyncFileItem(BaseModel):
    path: str = Field(..., description="Path relative to the user's health_data folder")
    content_base64: str = Field(..., description="File body, base64-encoded")


class SyncFilesBody(BaseModel):
    files: list[SyncFileItem] = Field(..., min_length=1, max_length=MAX_FILES_PER_REQUEST)


class SyncFilesResponse(BaseModel):
    written: list[str]
    synced_to_nextcloud: bool


@router.get("/state")
async def get_health_sync_state(
    user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, Any]:
    db = await get_db()
    health_root = await db.get_user_health_data_relative(user["id"])
    kb_root = resolve_kb_root(user)
    state_path = resolve_health_file(kb_root, health_root, "sync_state.json")
    if not state_path.is_file():
        raise APIError("not_found", "sync_state.json не найден", status_code=404)
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise APIError(
            "invalid_state",
            "sync_state.json повреждён",
            status_code=500,
            detail=str(exc),
        )


@router.post("/files", response_model=SyncFilesResponse)
async def upload_health_sync_files(
    user: Annotated[dict[str, Any], Depends(get_api_user)],
    body: SyncFilesBody,
) -> SyncFilesResponse:
    db = await get_db()
    from kb_app_api.storage.union import ensure_union_layout

    await ensure_union_layout(user)
    health_root = await db.get_user_health_data_relative(user["id"])
    kb_root = resolve_kb_root(user)
    written_relative: list[str] = []
    vault_paths: list[str] = []

    for item in body.files:
        try:
            relative_path = validate_health_file_path(item.path)
        except ValueError as exc:
            raise APIError(
                "validation_error",
                "Некорректный путь файла",
                detail=f"{item.path}: {exc}",
            )
        try:
            payload = base64.b64decode(item.content_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise APIError(
                "validation_error",
                "Некорректный content_base64",
                detail=f"{item.path}: {exc}",
            )
        if len(payload) > MAX_FILE_BYTES:
            raise APIError(
                "validation_error",
                f"Файл слишком большой (>{MAX_FILE_BYTES} bytes)",
                detail=item.path,
            )
        target = resolve_health_file(kb_root, health_root, relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        written_relative.append(relative_path)
        try:
            # LOCAL_KB-relative (boards invalidate / post-sync)
            vault_paths.append(str(target.relative_to(kb_base())).replace("\\", "/"))
        except ValueError:
            vault_paths.append(f"{health_root}/{relative_path}")

    synced = False
    try:
        from services.sync_service import SyncService

        from kb_app_api.storage.bindings import PROVIDER_NEXTCLOUD, binding_from_user_cache
        from kb_app_api.storage.union import sync_routed_changes
        from kb_app_api.vault_paths import to_vault_relative

        rows = await db.list_storage_bindings(int(user["id"]))
        nextcloud = next((row for row in rows if row.get("provider") == PROVIDER_NEXTCLOUD), None)
        sync = SyncService.for_user(user, binding=nextcloud or binding_from_user_cache(user))
        changes = [
            {"path": to_vault_relative(user, vault_path), "type": "modified"}
            for vault_path in vault_paths
        ]
        await sync_routed_changes(user, changes)
        synced = bool(sync.enabled)
    except Exception:
        logger.exception("Health sync Nextcloud upload failed")
        synced = False

    post_sync: dict[str, object] = {}
    try:
        from utils.health_pipeline import run_health_post_sync

        dates = {
            validate_health_file_path(item.path).split("/")[-1].replace(".json", "")[:10]
            for item in body.files
            if item.path.endswith(".json")
        }
        trigger_date = max(dates) if dates else ""
        post_sync = run_health_post_sync(kb_root, trigger_date, vault_paths)
    except Exception:
        logger.exception("Health post-sync pipeline failed")

    try:
        from kb_app_api.boards.invalidate import invalidate_boards_for_paths

        await invalidate_boards_for_paths(vault_paths)
    except Exception:
        logger.exception("Boards invalidate after health sync failed")

    return SyncFilesResponse(written=written_relative, synced_to_nextcloud=synced)
