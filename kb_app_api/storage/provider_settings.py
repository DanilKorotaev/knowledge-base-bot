"""Instance settings for optional storage providers.

Yandex Disk stays off until an admin stores an OAuth client id, an encrypted
client secret, and a redirect URI, then turns the provider on. The plaintext
secret is never written to logs or returned by the API.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from database.postgresql_db import PostgreSQLDatabase
from database.sqlite_db import SQLiteDatabase
from utils.db_helpers import get_db

from kb_app_api.nc_token_crypto import encrypt_nc_token

logger = logging.getLogger(__name__)

PROVIDER_YANDEX_DISK = "yandex_disk"
_SETTINGS_KEY = "storage.yandex_disk"
_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,128}$")

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""
_PG_DDL = """
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""


KEEP_STORED = object()


def _stored_limit(value: Any) -> int | None:
    try:
        return _optional_limit(value)
    except ValueError:
        return None


def _optional_limit(value: Any) -> int | None:
    """A positive cap. Empty, zero, and negative mean unlimited."""
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit") from exc
    if number <= 0:
        return None
    if number > 1_000_000_000:
        raise ValueError("limit")
    return number


@dataclass(frozen=True)
class YandexDiskProviderSettings:
    enabled: bool = False
    client_id: str = ""
    client_secret_enc: str = ""
    redirect_uri: str = ""
    max_files: int | None = None
    max_bytes: int | None = None

    def ready(self) -> bool:
        return bool(
            self.enabled
            and self.client_id
            and self.client_secret_enc
            and self.redirect_uri
        )

    def public(self) -> dict[str, Any]:
        """Admin view. The secret is only a flag, never the ciphertext or plaintext."""
        return {
            "provider": PROVIDER_YANDEX_DISK,
            "enabled": self.ready(),
            "client_id": self.client_id,
            "client_secret_set": bool(self.client_secret_enc),
            "redirect_uri": self.redirect_uri,
            "max_files": self.max_files,
            "max_bytes": self.max_bytes,
        }


def validate_client_id(value: str) -> str:
    client_id = (value or "").strip()
    if client_id and not _CLIENT_ID_RE.fullmatch(client_id):
        raise ValueError("client_id")
    return client_id


def validate_redirect_uri(value: str) -> str:
    redirect_uri = (value or "").strip()
    if not redirect_uri:
        return ""
    parsed = urlparse(redirect_uri)
    host = (parsed.hostname or "").lower()
    local = host in {"localhost", "127.0.0.1"}
    if parsed.scheme == "https" and parsed.netloc:
        return redirect_uri
    if parsed.scheme == "http" and local:
        return redirect_uri
    raise ValueError("redirect_uri")


def validate_client_secret(value: str) -> str:
    secret = value.strip()
    if len(secret) < 8 or len(secret) > 256 or any(ch in secret for ch in "\r\n"):
        raise ValueError("client_secret")
    return secret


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


async def _ensure_table() -> None:
    db = await get_db()
    if isinstance(db, SQLiteDatabase):
        import aiosqlite

        async with aiosqlite.connect(db.db_path) as conn:
            await conn.execute(_SQLITE_DDL)
            await conn.commit()
        return
    if isinstance(db, PostgreSQLDatabase) and db.pool is not None:
        async with db.pool.acquire() as conn:
            await conn.execute(_PG_DDL)
        return
    logger.warning("storage provider settings: unknown db type %s", type(db))


async def _fetch_value() -> str | None:
    await _ensure_table()
    db = await get_db()
    sql = "SELECT value FROM app_settings WHERE key = ?"
    if isinstance(db, SQLiteDatabase):
        import aiosqlite

        async with aiosqlite.connect(db.db_path) as conn:
            cursor = await conn.execute(sql, (_SETTINGS_KEY,))
            row = await cursor.fetchone()
            return str(row[0]) if row else None
    assert isinstance(db, PostgreSQLDatabase) and db.pool is not None
    async with db.pool.acquire() as conn:
        row = await conn.fetchrow(_placeholders(sql, True), _SETTINGS_KEY)
        if not row:
            return None
        return str(row["value"])


async def _store_value(raw: str) -> None:
    await _ensure_table()
    db = await get_db()
    sql = """
        INSERT INTO app_settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
    """
    if isinstance(db, SQLiteDatabase):
        import aiosqlite

        async with aiosqlite.connect(db.db_path) as conn:
            await conn.execute(sql, (_SETTINGS_KEY, raw))
            await conn.commit()
        return
    assert isinstance(db, PostgreSQLDatabase) and db.pool is not None
    async with db.pool.acquire() as conn:
        await conn.execute(_placeholders(sql, True), _SETTINGS_KEY, raw)


def _from_json(raw: str | None) -> YandexDiskProviderSettings:
    if not raw:
        return YandexDiskProviderSettings()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("storage provider settings: ignoring unreadable yandex_disk row")
        return YandexDiskProviderSettings()
    if not isinstance(data, dict):
        return YandexDiskProviderSettings()
    return YandexDiskProviderSettings(
        enabled=bool(data.get("enabled")),
        client_id=str(data.get("client_id") or ""),
        client_secret_enc=str(data.get("client_secret_enc") or ""),
        redirect_uri=str(data.get("redirect_uri") or ""),
        max_files=_stored_limit(data.get("max_files")),
        max_bytes=_stored_limit(data.get("max_bytes")),
    )


async def load_yandex_disk_settings() -> YandexDiskProviderSettings:
    return _from_json(await _fetch_value())


async def save_yandex_disk_settings(
    *,
    enabled: bool,
    client_id: str,
    redirect_uri: str,
    client_secret: str | None,
    max_files: Any = KEEP_STORED,
    max_bytes: Any = KEEP_STORED,
) -> YandexDiskProviderSettings:
    """Persist settings. ``client_secret`` None keeps the stored ciphertext.

    Omitted limits keep the stored caps. ``None`` or ``0`` clears a cap.
    """
    current = await load_yandex_disk_settings()
    try:
        client_id = validate_client_id(client_id)
        redirect_uri = validate_redirect_uri(redirect_uri)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc

    secret_enc = current.client_secret_enc
    rotated = False
    if client_secret is not None:
        try:
            plaintext = validate_client_secret(client_secret)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        secret_enc = encrypt_nc_token(plaintext)
        rotated = True

    stored = YandexDiskProviderSettings(
        enabled=enabled,
        client_id=client_id,
        client_secret_enc=secret_enc,
        redirect_uri=redirect_uri,
        max_files=current.max_files if max_files is KEEP_STORED else _optional_limit(max_files),
        max_bytes=current.max_bytes if max_bytes is KEEP_STORED else _optional_limit(max_bytes),
    )
    if enabled and not stored.ready():
        raise ValueError("incomplete")

    payload = {
        "enabled": stored.enabled,
        "client_id": stored.client_id,
        "client_secret_enc": stored.client_secret_enc,
        "redirect_uri": stored.redirect_uri,
        "max_files": stored.max_files,
        "max_bytes": stored.max_bytes,
    }
    await _store_value(json.dumps(payload, separators=(",", ":")))
    logger.info(
        "yandex_disk provider settings updated enabled=%s secret_rotated=%s",
        stored.ready(),
        rotated,
    )
    return stored
