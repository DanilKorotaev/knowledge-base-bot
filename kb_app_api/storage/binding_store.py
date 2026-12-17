"""Writes for storage bindings and one-time OAuth states.

The Nextcloud row is still maintained by the database layer. Yandex Disk
uses these helpers so a reconnect replaces tokens without wiping the folder
the user already picked.
"""
from __future__ import annotations

import json
import time
from typing import Any

from database.postgresql_db import PostgreSQLDatabase
from database.sqlite_db import SQLiteDatabase
from utils.db_helpers import get_db

from kb_app_api.storage.bindings import normalize_binding_row

PROVIDER_YANDEX_DISK = "yandex_disk"
LABEL_YANDEX_DISK = "Яндекс.Диск"
LOCAL_SUBDIR = "workspaces/yandex-disk"

_STATES_SQLITE = """
CREATE TABLE IF NOT EXISTS storage_oauth_states (
    state TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    expires_at INTEGER NOT NULL
)
"""
_STATES_PG = """
CREATE TABLE IF NOT EXISTS storage_oauth_states (
    state TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    expires_at BIGINT NOT NULL
)
"""


def _placeholders(sql: str, postgres: bool) -> str:
    if not postgres:
        return sql
    out: list[str] = []
    index = 0
    for char in sql:
        if char == "?":
            index += 1
            out.append(f"${index}")
        else:
            out.append(char)
    return "".join(out)


async def _ensure_states() -> None:
    db = await get_db()
    if isinstance(db, SQLiteDatabase):
        import aiosqlite

        async with aiosqlite.connect(db.db_path) as conn:
            await conn.execute(_STATES_SQLITE)
            await conn.commit()
        return
    assert isinstance(db, PostgreSQLDatabase) and db.pool is not None
    async with db.pool.acquire() as conn:
        await conn.execute(_STATES_PG)


async def _fetchone(sql: str, args: tuple[Any, ...]) -> dict[str, Any] | None:
    db = await get_db()
    if isinstance(db, SQLiteDatabase):
        import aiosqlite

        async with aiosqlite.connect(db.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            cursor = await conn.execute(sql, args)
            row = await cursor.fetchone()
            return dict(row) if row else None
    assert isinstance(db, PostgreSQLDatabase) and db.pool is not None
    async with db.pool.acquire() as conn:
        row = await conn.fetchrow(_placeholders(sql, True), *args)
        return dict(row) if row else None


async def _execute(sql: str, args: tuple[Any, ...]) -> None:
    db = await get_db()
    if isinstance(db, SQLiteDatabase):
        import aiosqlite

        async with aiosqlite.connect(db.db_path) as conn:
            await conn.execute(sql, args)
            await conn.commit()
        return
    assert isinstance(db, PostgreSQLDatabase) and db.pool is not None
    async with db.pool.acquire() as conn:
        await conn.execute(_placeholders(sql, True), *args)


def _binding(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    return normalize_binding_row(row)


async def save_oauth_state(state: str, user_id: int, *, ttl_seconds: int = 600) -> None:
    await _ensure_states()
    expires = int(time.time()) + ttl_seconds
    await _execute(
        "DELETE FROM storage_oauth_states WHERE expires_at < ?",
        (int(time.time()),),
    )
    await _execute(
        """
        INSERT INTO storage_oauth_states (state, user_id, provider, expires_at)
        VALUES (?, ?, ?, ?)
        """,
        (state, user_id, PROVIDER_YANDEX_DISK, expires),
    )


async def consume_oauth_state(state: str) -> int | None:
    """Return the user id and forget the state. Expired states return None."""
    await _ensure_states()
    row = await _fetchone(
        "SELECT user_id, expires_at FROM storage_oauth_states WHERE state = ?",
        (state,),
    )
    if not row:
        return None
    await _execute("DELETE FROM storage_oauth_states WHERE state = ?", (state,))
    if int(row["expires_at"]) < int(time.time()):
        return None
    return int(row["user_id"])


async def get_binding_for_user(user_id: int, binding_id: int) -> dict[str, Any] | None:
    row = await _fetchone(
        """
        SELECT id, user_id, provider, label, remote_root, local_subdir,
               credentials_enc, status, meta, created_at, updated_at
        FROM user_storage_bindings
        WHERE id = ? AND user_id = ?
        """,
        (binding_id, user_id),
    )
    return _binding(row)


async def upsert_yandex_binding(
    user_id: int,
    *,
    credentials_enc: str,
) -> dict[str, Any]:
    meta = json.dumps({"folder_chosen": False}, separators=(",", ":"))
    db = await get_db()
    postgres = isinstance(db, PostgreSQLDatabase)
    now = "NOW()" if postgres else "CURRENT_TIMESTAMP"
    sql = f"""
        INSERT INTO user_storage_bindings (
            user_id, provider, label, remote_root, local_subdir,
            credentials_enc, status, meta, updated_at
        ) VALUES (?, ?, ?, '/', ?, ?, 'active', ?, {now})
        ON CONFLICT(user_id, provider) DO UPDATE SET
            credentials_enc = excluded.credentials_enc,
            status = 'active',
            local_subdir = excluded.local_subdir,
            updated_at = {now}
    """
    await _execute(
        sql,
        (
            user_id,
            PROVIDER_YANDEX_DISK,
            LABEL_YANDEX_DISK,
            LOCAL_SUBDIR,
            credentials_enc,
            meta,
        ),
    )
    row = await _fetchone(
        """
        SELECT id, user_id, provider, label, remote_root, local_subdir,
               credentials_enc, status, meta, created_at, updated_at
        FROM user_storage_bindings
        WHERE user_id = ? AND provider = ?
        """,
        (user_id, PROVIDER_YANDEX_DISK),
    )
    binding = _binding(row)
    assert binding is not None
    return binding


async def update_binding_credentials(
    user_id: int,
    binding_id: int,
    *,
    credentials_enc: str,
    status: str,
) -> None:
    db = await get_db()
    now = "NOW()" if isinstance(db, PostgreSQLDatabase) else "CURRENT_TIMESTAMP"
    await _execute(
        f"""
        UPDATE user_storage_bindings
        SET credentials_enc = ?, status = ?, updated_at = {now}
        WHERE id = ? AND user_id = ?
        """,
        (credentials_enc, status, binding_id, user_id),
    )


async def delete_yandex_binding(user_id: int, binding_id: int) -> bool:
    """Drop the Yandex row and its tokens. Returns false when it is not this user's."""
    existing = await get_binding_for_user(user_id, binding_id)
    if not existing or existing.get("provider") != PROVIDER_YANDEX_DISK:
        return False
    await _execute(
        """
        DELETE FROM user_storage_bindings
        WHERE id = ? AND user_id = ? AND provider = ?
        """,
        (binding_id, user_id, PROVIDER_YANDEX_DISK),
    )
    return True


async def set_binding_folder(user_id: int, binding_id: int, remote_root: str) -> dict[str, Any] | None:
    db = await get_db()
    now = "NOW()" if isinstance(db, PostgreSQLDatabase) else "CURRENT_TIMESTAMP"
    meta = json.dumps({"folder_chosen": True}, separators=(",", ":"))
    await _execute(
        f"""
        UPDATE user_storage_bindings
        SET remote_root = ?, meta = ?, updated_at = {now}
        WHERE id = ? AND user_id = ? AND provider = ?
        """,
        (remote_root, meta, binding_id, user_id, PROVIDER_YANDEX_DISK),
    )
    return await get_binding_for_user(user_id, binding_id)


async def set_nextcloud_union_layout(user_id: int, local_subdir: str, meta: dict[str, Any]) -> None:
    db = await get_db()
    now = "NOW()" if isinstance(db, PostgreSQLDatabase) else "CURRENT_TIMESTAMP"
    await _execute(
        f"""
        UPDATE user_storage_bindings
        SET local_subdir = ?, meta = ?, updated_at = {now}
        WHERE user_id = ? AND provider = 'nextcloud'
        """,
        (local_subdir, json.dumps(meta, separators=(",", ":")), user_id),
    )


async def set_binding_status(user_id: int, binding_id: int, status: str) -> None:
    db = await get_db()
    now = "NOW()" if isinstance(db, PostgreSQLDatabase) else "CURRENT_TIMESTAMP"
    await _execute(
        f"""
        UPDATE user_storage_bindings
        SET status = ?, updated_at = {now}
        WHERE id = ? AND user_id = ?
        """,
        (status, binding_id, user_id),
    )
