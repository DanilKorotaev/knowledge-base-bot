"""Union vault layout: one Cursor cwd, one folder per disk.

``users/<login>/workspaces/nextcloud`` mirrors Nextcloud.
``users/<login>/workspaces/yandex-disk`` mirrors the chosen Yandex folder.
Chat uploads stay at the vault root and are not a disk.
"""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any

from kb_app_api.storage.binding_store import PROVIDER_YANDEX_DISK, set_nextcloud_union_layout
from kb_app_api.storage.bindings import (
    PROVIDER_NEXTCLOUD,
    local_root_for_binding,
)
from kb_app_api.vault_paths import absolute_vault_root

logger = logging.getLogger(__name__)

NEXTCLOUD_SUBDIR = "workspaces/nextcloud"
MARKER_NAME = ".union-ready"
_SKIP_ROOT_NAMES = frozenset({
    "workspaces",
    ".kb_app_api_uploads",
    ".cursor",
    ".git",
})
_PATH_KEYS = frozenset({"path", "script_path"})

README_TEXT = """# Хранилища

Корень этой папки — не отдельный диск. Файлы лежат в `workspaces/`. Не спрашивай, какой диск выбрать.

- `workspaces/nextcloud/` — база в Nextcloud. Новые заметки, HealthData и доски пиши сюда.
- `workspaces/yandex-disk/` — выбранная папка Яндекс.Диска. Правки здесь уходят только на Яндекс.

Служебные загрузки чата (`.kb_app_api_uploads`) остаются в корне и на диск не зеркалятся.
"""


def route_changes(
    changes: list[dict[str, Any]],
    bindings: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Split vault-relative changes by the longest matching ``local_subdir``.

    Paths that match no binding are left unsynced (README, chat uploads).
    Returned paths are relative to that binding's local folder.
    """
    ranked = sorted(
        (row for row in bindings if (row.get("status") or "") == "active"),
        key=lambda row: len((row.get("local_subdir") or "").strip("/")),
        reverse=True,
    )
    grouped: dict[int, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    for change in changes:
        raw = str(change.get("path") or "").replace("\\", "/").strip().lstrip("/")
        if not raw or raw.startswith(".."):
            continue
        match: dict[str, Any] | None = None
        prefix = ""
        for row in ranked:
            sub = (row.get("local_subdir") or "").strip().strip("/")
            if not sub:
                if match is None:
                    match = row
                    prefix = ""
                continue
            if raw == sub or raw.startswith(sub + "/"):
                match = row
                prefix = sub
                break
        if match is None:
            continue
        relative = raw[len(prefix):].lstrip("/") if prefix else raw
        if not relative:
            continue
        item = dict(change)
        item["path"] = relative
        key = id(match)
        bucket = grouped.get(key)
        if bucket is None:
            grouped[key] = (match, [item])
        else:
            bucket[1].append(item)
    return list(grouped.values())


def prefix_stored_path(value: str) -> str:
    text = (value or "").replace("\\", "/").strip().lstrip("/")
    if not text or text.startswith("workspaces/") or text.startswith("."):
        return value
    return f"{NEXTCLOUD_SUBDIR}/{text}"


def rewrite_definition(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key in _PATH_KEYS and isinstance(item, str):
                out[key] = prefix_stored_path(item)
            else:
                out[key] = rewrite_definition(item)
        return out
    if isinstance(value, list):
        return [rewrite_definition(item) for item in value]
    return value


def union_ready(vault: Path) -> bool:
    return (vault / "workspaces" / MARKER_NAME).is_file()


def placed_path(vault: Path, vault_relative: str) -> Path:
    """Where a vault-relative path lives after the union move."""
    rel = (vault_relative or "").replace("\\", "/").strip().lstrip("/")
    if (
        union_ready(vault)
        and rel
        and not rel.startswith("workspaces/")
        and not rel.startswith(".")
    ):
        rel = f"{NEXTCLOUD_SUBDIR}/{rel}"
    return vault.joinpath(*Path(rel).parts) if rel else vault


def migrate_vault_tree(vault: Path) -> list[str]:
    """Move the old vault root into ``workspaces/nextcloud``. Idempotent."""
    vault.mkdir(parents=True, exist_ok=True)
    marker = vault / "workspaces" / MARKER_NAME
    if marker.is_file():
        _write_readme(vault)
        return []
    destination = vault / NEXTCLOUD_SUBDIR
    destination.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    for child in sorted(vault.iterdir(), key=lambda path: path.name):
        if child.name in _SKIP_ROOT_NAMES:
            continue
        target = destination / child.name
        if target.exists():
            raise RuntimeError(f"union migrate refused to overwrite {target.name}")
        shutil.move(str(child), str(target))
        moved.append(child.name)
    marker.write_text(
        json.dumps({"moved": moved}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    _write_readme(vault)
    return moved


def _write_readme(vault: Path) -> None:
    readme = vault / "README.md"
    if readme.is_file() and "workspaces/nextcloud/" in readme.read_text(encoding="utf-8"):
        return
    readme.write_text(README_TEXT, encoding="utf-8")


async def ensure_union_layout(user: dict[str, Any]) -> None:
    """Move this user's vault once, then point the Nextcloud binding at it."""
    from utils.db_helpers import get_db

    user_id = int(user["id"])
    vault = absolute_vault_root(user)
    already = union_ready(vault)
    moved = migrate_vault_tree(vault)
    db = await get_db()
    rows = await db.list_storage_bindings(user_id)
    nextcloud = next((row for row in rows if row.get("provider") == PROVIDER_NEXTCLOUD), None)
    if nextcloud is not None and (nextcloud.get("local_subdir") or "").strip("/") != NEXTCLOUD_SUBDIR:
        meta = dict(nextcloud.get("meta") or {})
        meta["layout"] = "union"
        await set_nextcloud_union_layout(user_id, NEXTCLOUD_SUBDIR, meta)
    if not already:
        health = await db.get_user_health_data_relative(user_id)
        prefixed = prefix_stored_path(health or "HealthData")
        if prefixed != (health or ""):
            await db.set_user_health_data_relative(user_id, prefixed)
        await _rewrite_board_definitions(user_id)
    if moved:
        logger.info("union layout user_id=%s moved=%s", user_id, ",".join(moved))


async def pull_bindings(user: dict[str, Any]) -> None:
    """Download each active disk into its workspace before the agent runs."""
    from services.sync_service import SyncService
    from utils.db_helpers import get_db

    from kb_app_api.storage import yandex_disk

    db = await get_db()
    rows = await db.list_storage_bindings(int(user["id"]))
    vault = absolute_vault_root(user)
    for row in rows:
        if (row.get("status") or "") != "active":
            continue
        if row.get("provider") == PROVIDER_NEXTCLOUD:
            sync = SyncService.for_user(user, binding=row)
            if not sync.enabled:
                continue
            try:
                await sync.sync_from_nextcloud(show_notification=False)
            except Exception:
                logger.warning("union nextcloud pull failed user_id=%s", user.get("id"))
        elif row.get("provider") == PROVIDER_YANDEX_DISK:
            meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
            remote = str(row.get("remote_root") or "/").strip() or "/"
            if not meta.get("folder_chosen") or remote == "/":
                continue
            try:
                await yandex_disk.sync_folder(row, local_root_for_binding(vault, row))
            except Exception as exc:
                logger.warning(
                    "union yandex pull failed user_id=%s error=%s",
                    user.get("id"),
                    getattr(exc, "message", None) or type(exc).__name__,
                )


async def sync_routed_changes(user: dict[str, Any], changes: list[dict[str, Any]]) -> bool:
    """Upload vault-relative changes to the one disk whose folder matches."""
    from services.sync_service import SyncService
    from utils.db_helpers import get_db

    from kb_app_api.storage import yandex_disk

    if not changes:
        return True
    db = await get_db()
    rows = await db.list_storage_bindings(int(user["id"]))
    if not rows:
        from kb_app_api.storage.bindings import binding_from_user_cache

        rows = [binding_from_user_cache(user)]
    vault = absolute_vault_root(user)
    ok = True
    for binding, subset in route_changes(changes, rows):
        provider = binding.get("provider")
        if provider == PROVIDER_NEXTCLOUD:
            sync = SyncService.for_user(user, binding=binding)
            if sync.enabled and not await sync.sync_changes(subset):
                ok = False
        elif provider == PROVIDER_YANDEX_DISK:
            try:
                await yandex_disk.push_changes(
                    binding,
                    local_root_for_binding(vault, binding),
                    subset,
                )
            except Exception:
                logger.warning("union yandex push failed user_id=%s", user.get("id"))
                ok = False
    return ok


async def _rewrite_board_definitions(user_id: int) -> None:
    from database.postgresql_db import PostgreSQLDatabase
    from database.sqlite_db import SQLiteDatabase
    from utils.db_helpers import get_db

    db = await get_db()
    try:
        if isinstance(db, SQLiteDatabase):
            import aiosqlite

            async with aiosqlite.connect(db.db_path) as conn:
                conn.row_factory = aiosqlite.Row
                cursor = await conn.execute(
                    "SELECT id, definition_json FROM kb_app_boards WHERE user_id = ?",
                    (user_id,),
                )
                rows = await cursor.fetchall()
                for row in rows:
                    updated = _prefixed_definition(row["definition_json"])
                    if updated is None:
                        continue
                    await conn.execute(
                        "UPDATE kb_app_boards SET definition_json = ? WHERE user_id = ? AND id = ?",
                        (updated, user_id, row["id"]),
                    )
                await conn.commit()
            return
        assert isinstance(db, PostgreSQLDatabase) and db.pool is not None
        async with db.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, definition_json FROM kb_app_boards WHERE user_id = $1",
                user_id,
            )
            for row in rows:
                updated = _prefixed_definition(row["definition_json"])
                if updated is None:
                    continue
                await conn.execute(
                    "UPDATE kb_app_boards SET definition_json = $1 WHERE user_id = $2 AND id = $3",
                    updated,
                    user_id,
                    row["id"],
                )
    except Exception:
        logger.info("union board path rewrite skipped user_id=%s", user_id)


def _prefixed_definition(raw: Any) -> str | None:
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, (dict, list)):
        return None
    rewritten = rewrite_definition(parsed)
    if rewritten == parsed:
        return None
    return json.dumps(rewritten, ensure_ascii=False, separators=(",", ":"))
