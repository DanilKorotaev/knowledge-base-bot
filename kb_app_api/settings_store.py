"""Persisted app_settings (shared table with crash-log switch)."""
from __future__ import annotations

from typing import Any, Optional

from kb_app_api.crash_logs.schema import ensure_crash_log_schema
from database.postgresql_db import PostgreSQLDatabase
from database.sqlite_db import SQLiteDatabase
from utils.db_helpers import get_db

STT_DEFAULT_KEY = "stt_default_provider"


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


async def _fetchone(sql: str, args: tuple[Any, ...]) -> dict[str, Any] | None:
    await ensure_crash_log_schema()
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
    await ensure_crash_log_schema()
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


async def get_setting(key: str) -> Optional[str]:
    row = await _fetchone("SELECT value FROM app_settings WHERE key = ?", (key,))
    if not row:
        return None
    value = row.get("value")
    return None if value is None else str(value)


async def set_setting(key: str, value: str) -> None:
    await _execute(
        """
        INSERT INTO app_settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


async def get_stt_default_provider(*, env_fallback: str = "auto") -> str:
    from services.stt_resolve import normalize_stt_provider

    raw = await get_setting(STT_DEFAULT_KEY)
    if raw is None or not str(raw).strip():
        return normalize_stt_provider(env_fallback, default="auto")
    return normalize_stt_provider(raw, default="auto")


async def set_stt_default_provider(provider: str) -> str:
    from services.stt_resolve import normalize_stt_provider

    normalized = normalize_stt_provider(provider, default="auto")
    await set_setting(STT_DEFAULT_KEY, normalized)
    return normalized
