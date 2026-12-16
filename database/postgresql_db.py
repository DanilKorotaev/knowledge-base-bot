"""
Реализация работы с PostgreSQL
"""
import asyncpg
import json
from datetime import datetime
from typing import Optional, List, Dict, Any, Union
from .base import DatabaseInterface
from config import config

_BINDING_SELECT = """
    id, user_id, provider, label, remote_root, local_subdir,
    credentials_enc, status, meta, created_at, updated_at
"""

_PG_NEXTCLOUD_BINDING_BACKFILL = """
INSERT INTO user_storage_bindings (
    user_id, provider, label, remote_root, local_subdir,
    credentials_enc, status, meta
)
SELECT
    id, 'nextcloud', 'Nextcloud',
    COALESCE(NULLIF(kb_folder, ''), '/'),
    '',
    nc_app_password_enc,
    CASE
        WHEN nc_app_password_enc IS NOT NULL AND nc_app_password_enc <> ''
        THEN 'active' ELSE 'disabled'
    END,
    '{"layout":"vault-root"}'
FROM users
WHERE (nextcloud_username IS NOT NULL AND nextcloud_username <> '')
   OR (nc_app_password_enc IS NOT NULL AND nc_app_password_enc <> '')
ON CONFLICT (user_id, provider) DO NOTHING
"""

_PG_NEXTCLOUD_BINDING_UPSERT = """
INSERT INTO user_storage_bindings (
    user_id, provider, label, remote_root, local_subdir,
    credentials_enc, status, meta, updated_at
)
SELECT
    id, 'nextcloud', 'Nextcloud',
    COALESCE(NULLIF(kb_folder, ''), '/'),
    '',
    nc_app_password_enc,
    CASE
        WHEN nc_app_password_enc IS NOT NULL AND nc_app_password_enc <> ''
        THEN 'active' ELSE 'disabled'
    END,
    '{"layout":"vault-root"}',
    NOW()
FROM users
WHERE id = $1
ON CONFLICT (user_id, provider) DO UPDATE SET
    remote_root = EXCLUDED.remote_root,
    credentials_enc = EXCLUDED.credentials_enc,
    status = EXCLUDED.status,
    updated_at = NOW()
"""


class PostgreSQLDatabase(DatabaseInterface):
    """Реализация работы с PostgreSQL"""
    
    def __init__(self):
        self.pool: Optional[asyncpg.Pool] = None
    
    async def connect(self) -> None:
        """Подключение к базе данных"""
        self.pool = await asyncpg.create_pool(
            host=config.DB_HOST,
            port=config.DB_PORT,
            user=config.DB_USER,
            password=config.DB_PASSWORD,
            database=config.DB_NAME,
            min_size=1,
            max_size=10
        )
    
    async def close(self) -> None:
        """Закрытие соединения"""
        if self.pool:
            await self.pool.close()
    
    async def init_db(self) -> None:
        """Инициализация базы данных"""
        async with self.pool.acquire() as conn:
            # Создание таблиц
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    telegram_id BIGINT UNIQUE NOT NULL,
                    username VARCHAR(255),
                    is_allowed BOOLEAN DEFAULT FALSE,
                    is_admin BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT NOW()
                )
            """)
            
            # Миграция: добавить поля is_allowed и is_admin, если их нет
            # Проверяем существование колонок
            column_check = await conn.fetch("""
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name='users' AND column_name IN (
                    'is_allowed', 'is_admin', 'health_data_relative', 'stt_provider'
                )
            """)
            existing_columns = {row['column_name'] for row in column_check}
            
            if 'is_allowed' not in existing_columns:
                await conn.execute("""
                    ALTER TABLE users ADD COLUMN is_allowed BOOLEAN DEFAULT FALSE
                """)
            
            if 'is_admin' not in existing_columns:
                await conn.execute("""
                    ALTER TABLE users ADD COLUMN is_admin BOOLEAN DEFAULT FALSE
                """)

            if 'health_data_relative' not in existing_columns:
                await conn.execute("""
                    ALTER TABLE users ADD COLUMN health_data_relative VARCHAR(255) DEFAULT 'HealthData'
                """)

            if 'stt_provider' not in existing_columns:
                await conn.execute("""
                    ALTER TABLE users ADD COLUMN stt_provider VARCHAR(32) DEFAULT 'auto'
                """)
            
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER REFERENCES users(id),
                    session_type VARCHAR(50) NOT NULL,
                    status VARCHAR(50) DEFAULT 'active',
                    context_files TEXT[],
                    cursor_chat_id VARCHAR(255),
                    display_title VARCHAR(500),
                    created_at TIMESTAMP DEFAULT NOW(),
                    updated_at TIMESTAMP DEFAULT NOW()
                )
            """)
            
            # Миграция: добавить поле cursor_chat_id, если его нет
            session_column_check = await conn.fetch("""
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name='sessions' AND column_name = 'cursor_chat_id'
            """)
            if not session_column_check:
                await conn.execute("""
                    ALTER TABLE sessions ADD COLUMN cursor_chat_id VARCHAR(255)
                """)
            
            session_title_check = await conn.fetch("""
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name='sessions' AND column_name = 'display_title'
            """)
            if not session_title_check:
                await conn.execute("""
                    ALTER TABLE sessions ADD COLUMN display_title VARCHAR(500)
                """)
            
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id SERIAL PRIMARY KEY,
                    session_id INTEGER REFERENCES sessions(id),
                    role VARCHAR(20) NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT NOW()
                )
            """)

            message_column_check = await conn.fetch("""
                SELECT column_name
                FROM information_schema.columns
                WHERE table_name='messages' AND column_name = 'structured_ui'
            """)
            if not message_column_check:
                await conn.execute("""
                    ALTER TABLE messages ADD COLUMN structured_ui TEXT
                """)

            client_msg_column = await conn.fetch("""
                SELECT column_name
                FROM information_schema.columns
                WHERE table_name='messages' AND column_name = 'client_message_id'
            """)
            if not client_msg_column:
                await conn.execute("""
                    ALTER TABLE messages ADD COLUMN client_message_id VARCHAR(64)
                """)
            await conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_session_client_msg
                ON messages (session_id, client_message_id)
                WHERE client_message_id IS NOT NULL
            """)
            
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS attachments (
                    id SERIAL PRIMARY KEY,
                    session_id INTEGER REFERENCES sessions(id),
                    message_id INTEGER REFERENCES messages(id),
                    file_type VARCHAR(50) NOT NULL,
                    file_id VARCHAR(255) NOT NULL,
                    file_path VARCHAR(500),
                    file_name VARCHAR(255),
                    file_size INTEGER,
                    created_at TIMESTAMP DEFAULT NOW()
                )
            """)
            
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS transcriptions (
                    id SERIAL PRIMARY KEY,
                    attachment_id INTEGER REFERENCES attachments(id),
                    text TEXT NOT NULL,
                    language VARCHAR(10),
                    created_at TIMESTAMP DEFAULT NOW()
                )
            """)
            
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS file_changes (
                    id SERIAL PRIMARY KEY,
                    session_id INTEGER REFERENCES sessions(id),
                    file_path VARCHAR(500) NOT NULL,
                    change_type VARCHAR(50) NOT NULL,
                    old_content TEXT,
                    new_content TEXT,
                    file_hash VARCHAR(64),
                    created_at TIMESTAMP DEFAULT NOW()
                )
            """)
            
            # Создание индексов
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_file_changes_session 
                ON file_changes(session_id)
            """)
            
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_file_changes_path 
                ON file_changes(file_path)
            """)
            
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_file_changes_created 
                ON file_changes(created_at)
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS user_devices (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    device_token VARCHAR(512) NOT NULL,
                    platform VARCHAR(20) NOT NULL DEFAULT 'ios',
                    apns_environment VARCHAR(20) NOT NULL DEFAULT 'production',
                    app_version VARCHAR(50),
                    updated_at TIMESTAMP DEFAULT NOW(),
                    UNIQUE (user_id, device_token)
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_user_devices_user_id
                ON user_devices(user_id)
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS query_jobs (
                    id UUID PRIMARY KEY,
                    session_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    telegram_user_id BIGINT NOT NULL,
                    status TEXT NOT NULL,
                    query_text TEXT NOT NULL DEFAULT '',
                    use_knowledge_base BOOLEAN NOT NULL DEFAULT TRUE,
                    allow_structured_ui BOOLEAN NOT NULL DEFAULT FALSE,
                    attached_files_json TEXT,
                    error_message TEXT,
                    assistant_message_id INTEGER,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    started_at TIMESTAMPTZ,
                    finished_at TIMESTAMPTZ,
                    heartbeat_at TIMESTAMPTZ
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_query_jobs_status_created
                ON query_jobs(status, created_at)
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS query_job_events (
                    job_id UUID NOT NULL REFERENCES query_jobs(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    payload TEXT,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    PRIMARY KEY (job_id, seq)
                )
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS session_shares (
                    id SERIAL PRIMARY KEY,
                    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    expires_at TIMESTAMPTZ,
                    revoked_at TIMESTAMPTZ
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_session_shares_session
                ON session_shares(session_id)
            """)

            # KB App multi-user auth columns
            auth_cols = await conn.fetch("""
                SELECT column_name FROM information_schema.columns
                WHERE table_name='users'
            """)
            existing = {r["column_name"] for r in auth_cols}
            alter_specs = [
                ("login", "VARCHAR(255)"),
                ("password_hash", "TEXT"),
                ("email", "VARCHAR(255)"),
                ("role", "VARCHAR(32) DEFAULT 'user'"),
                ("must_change_password", "BOOLEAN DEFAULT FALSE"),
                ("signup_source", "VARCHAR(32)"),
                ("nextcloud_username", "VARCHAR(255)"),
                ("vault_root_relative", "VARCHAR(512)"),
                ("quota_bytes", "BIGINT"),
                ("cursor_isolation", "VARCHAR(32) DEFAULT 'strict'"),
                ("nc_app_password_enc", "TEXT"),
                ("kb_folder", "VARCHAR(512) DEFAULT '/'"),
            ]
            for name, typ in alter_specs:
                if name not in existing:
                    await conn.execute(f"ALTER TABLE users ADD COLUMN {name} {typ}")
            # telegram_id nullable for app-only accounts
            null_check = await conn.fetchval("""
                SELECT is_nullable FROM information_schema.columns
                WHERE table_name='users' AND column_name='telegram_id'
            """)
            if null_check == "NO":
                await conn.execute("""
                    ALTER TABLE users ALTER COLUMN telegram_id DROP NOT NULL
                """)
            await conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_users_login
                ON users (login) WHERE login IS NOT NULL
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS auth_refresh_sessions (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    expires_at TIMESTAMPTZ NOT NULL,
                    revoked_at TIMESTAMPTZ
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_auth_refresh_user
                ON auth_refresh_sessions(user_id)
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS user_storage_bindings (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    provider TEXT NOT NULL,
                    label TEXT,
                    remote_root TEXT NOT NULL DEFAULT '/',
                    local_subdir TEXT NOT NULL DEFAULT '',
                    credentials_enc TEXT,
                    status TEXT NOT NULL DEFAULT 'active',
                    meta TEXT,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    UNIQUE(user_id, provider)
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_storage_bindings_user
                ON user_storage_bindings(user_id)
            """)
            await conn.execute(_PG_NEXTCLOUD_BINDING_BACKFILL)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS telegram_link_tokens (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    purpose TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_at TEXT
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS telegram_channel_state (
                    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    active_session_id INTEGER
                )
            """)

    async def ensure_user(self, telegram_id: int, username: Optional[str] = None) -> Dict[str, Any]:
        """Создать или обновить пользователя"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                INSERT INTO users (telegram_id, username)
                VALUES ($1, $2)
                ON CONFLICT (telegram_id) 
                DO UPDATE SET username = EXCLUDED.username
                RETURNING id, telegram_id, username, is_allowed, is_admin, created_at,
                    login, password_hash, email, role, must_change_password, signup_source,
                    nextcloud_username, vault_root_relative, quota_bytes, cursor_isolation,
                    health_data_relative, nc_app_password_enc, kb_folder
            """, telegram_id, username)
            return self._normalize_user(dict(row))

    def _normalize_user(self, row: Dict[str, Any]) -> Dict[str, Any]:
        if not row.get("kb_folder"):
            row["kb_folder"] = "/"
        return row

    _PG_USER_SELECT = """
        id, telegram_id, username, is_allowed, is_admin, created_at,
        login, password_hash, email, role, must_change_password, signup_source,
        nextcloud_username, vault_root_relative, quota_bytes, cursor_isolation,
        health_data_relative, nc_app_password_enc, kb_folder
    """

    async def get_user_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {self._PG_USER_SELECT} FROM users WHERE id = $1",
                user_id,
            )
            return self._normalize_user(dict(row)) if row else None

    async def get_user_by_telegram_id(self, telegram_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {self._PG_USER_SELECT} FROM users WHERE telegram_id = $1",
                telegram_id,
            )
            return self._normalize_user(dict(row)) if row else None

    async def set_user_telegram_identity(
        self,
        user_id: int,
        telegram_id: int,
        username: Optional[str] = None,
    ) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE users
                SET telegram_id = $2,
                    username = COALESCE($3, username),
                    is_allowed = TRUE
                WHERE id = $1
                """,
                user_id,
                telegram_id,
                username,
            )

    async def clear_user_telegram_identity(self, user_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE users SET telegram_id = NULL WHERE id = $1",
                user_id,
            )
            await conn.execute(
                "DELETE FROM telegram_channel_state WHERE user_id = $1",
                user_id,
            )

    async def insert_telegram_link_token(
        self,
        token: str,
        user_id: int,
        purpose: str,
        expires_at: str,
    ) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO telegram_link_tokens (token, user_id, purpose, expires_at)
                VALUES ($1, $2, $3, $4)
                """,
                token,
                user_id,
                purpose,
                expires_at,
            )

    async def get_telegram_link_token(self, token: str) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT token, user_id, purpose, expires_at, used_at
                FROM telegram_link_tokens WHERE token = $1
                """,
                token,
            )
            return dict(row) if row else None

    async def mark_telegram_link_token_used(self, token: str, used_at: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE telegram_link_tokens SET used_at = $2 WHERE token = $1",
                token,
                used_at,
            )

    async def get_telegram_active_session_id(self, user_id: int) -> Optional[int]:
        async with self.pool.acquire() as conn:
            value = await conn.fetchval(
                "SELECT active_session_id FROM telegram_channel_state WHERE user_id = $1",
                user_id,
            )
            return int(value) if value is not None else None

    async def set_telegram_active_session_id(
        self, user_id: int, session_id: Optional[int]
    ) -> None:
        async with self.pool.acquire() as conn:
            if session_id is None:
                await conn.execute(
                    "DELETE FROM telegram_channel_state WHERE user_id = $1",
                    user_id,
                )
                return
            await conn.execute(
                """
                INSERT INTO telegram_channel_state (user_id, active_session_id)
                VALUES ($1, $2)
                ON CONFLICT (user_id) DO UPDATE SET active_session_id = EXCLUDED.active_session_id
                """,
                user_id,
                session_id,
            )

    async def get_user_by_login(self, login: str) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, telegram_id, username, is_allowed, is_admin, created_at,
                    login, password_hash, email, role, must_change_password, signup_source,
                    nextcloud_username, vault_root_relative, quota_bytes, cursor_isolation,
                    health_data_relative, nc_app_password_enc, kb_folder
                FROM users WHERE lower(login) = lower($1)
                """,
                login,
            )
            return self._normalize_user(dict(row)) if row else None

    async def count_login_users(self) -> int:
        async with self.pool.acquire() as conn:
            return int(await conn.fetchval("SELECT COUNT(*) FROM users WHERE login IS NOT NULL") or 0)

    async def list_app_users(self, *, limit: int = 200, offset: int = 0) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, telegram_id, username, is_allowed, is_admin, created_at,
                    login, password_hash, email, role, must_change_password, signup_source,
                    nextcloud_username, vault_root_relative, quota_bytes, cursor_isolation,
                    health_data_relative, nc_app_password_enc, kb_folder
                FROM users
                WHERE login IS NOT NULL
                ORDER BY id ASC
                LIMIT $1 OFFSET $2
                """,
                limit,
                offset,
            )
            return [self._normalize_user(dict(r)) for r in rows]

    async def update_app_user_fields(
        self,
        user_id: int,
        *,
        is_allowed: Optional[bool] = None,
        cursor_isolation: Optional[str] = None,
        quota_bytes: Optional[int] = None,
        role: Optional[str] = None,
        is_admin: Optional[bool] = None,
        email: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        user = await self.get_user_by_id(user_id)
        if not user or not user.get("login"):
            return None
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE users SET
                    is_allowed = COALESCE($2, is_allowed),
                    cursor_isolation = COALESCE($3, cursor_isolation),
                    quota_bytes = COALESCE($4, quota_bytes),
                    role = COALESCE($5, role),
                    is_admin = COALESCE($6, is_admin),
                    email = COALESCE($7, email)
                WHERE id = $1
                """,
                user_id,
                is_allowed,
                cursor_isolation,
                quota_bytes,
                role,
                is_admin,
                email,
            )
        return await self.get_user_by_id(user_id)

    async def create_app_user(
        self,
        *,
        login: str,
        password_hash: str,
        email: Optional[str] = None,
        role: str = "user",
        vault_root_relative: str,
        cursor_isolation: str = "strict",
        must_change_password: bool = False,
        signup_source: str = "self",
        nextcloud_username: Optional[str] = None,
        quota_bytes: Optional[int] = None,
        is_admin: bool = False,
    ) -> Dict[str, Any]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO users (
                    telegram_id, username, login, password_hash, email, role,
                    must_change_password, signup_source, nextcloud_username,
                    vault_root_relative, quota_bytes, cursor_isolation,
                    is_allowed, is_admin, kb_folder
                ) VALUES (
                    NULL, $1, $2, $3, $4, $5,
                    $6, $7, $8,
                    $9, $10, $11,
                    TRUE, $12, '/'
                )
                RETURNING id, telegram_id, username, is_allowed, is_admin, created_at,
                    login, password_hash, email, role, must_change_password, signup_source,
                    nextcloud_username, vault_root_relative, quota_bytes, cursor_isolation,
                    health_data_relative, nc_app_password_enc, kb_folder
                """,
                login,
                login,
                password_hash,
                email,
                role,
                must_change_password,
                signup_source,
                nextcloud_username or login,
                vault_root_relative,
                quota_bytes,
                cursor_isolation,
                is_admin,
            )
            user = self._normalize_user(dict(row))
            await self._upsert_nextcloud_binding_on(conn, int(user["id"]))
            return user

    async def update_user_password(
        self, user_id: int, password_hash: str, *, must_change_password: bool = False
    ) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE users
                SET password_hash = $2, must_change_password = $3
                WHERE id = $1
                """,
                user_id,
                password_hash,
                must_change_password,
            )

    async def set_user_nc_app_password_enc(
        self, user_id: int, nc_app_password_enc: Optional[str]
    ) -> None:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "UPDATE users SET nc_app_password_enc = $2 WHERE id = $1",
                    user_id,
                    nc_app_password_enc,
                )
                await self._upsert_nextcloud_binding_on(conn, user_id)

    async def set_user_kb_folder(self, user_id: int, kb_folder: str) -> str:
        folder = kb_folder or "/"
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "UPDATE users SET kb_folder = $2 WHERE id = $1",
                    user_id,
                    folder,
                )
                await self._upsert_nextcloud_binding_on(conn, user_id)
        return folder

    async def _upsert_nextcloud_binding_on(self, conn: Any, user_id: int) -> None:
        await conn.execute(_PG_NEXTCLOUD_BINDING_UPSERT, user_id)

    async def backfill_nextcloud_bindings(self) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(_PG_NEXTCLOUD_BINDING_BACKFILL)

    async def list_storage_bindings(self, user_id: int) -> List[Dict[str, Any]]:
        from kb_app_api.storage.bindings import normalize_binding_row

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                f"""
                SELECT {_BINDING_SELECT}
                FROM user_storage_bindings
                WHERE user_id = $1
                ORDER BY id
                """,
                user_id,
            )
        return [normalize_binding_row(dict(row)) for row in rows]

    async def create_refresh_session(
        self, user_id: int, token_hash: str, expires_at: datetime
    ) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO auth_refresh_sessions (user_id, token_hash, expires_at)
                VALUES ($1, $2, $3)
                """,
                user_id,
                token_hash,
                expires_at,
            )

    async def get_refresh_session(self, token_hash: str) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, user_id, token_hash, created_at, expires_at, revoked_at
                FROM auth_refresh_sessions WHERE token_hash = $1
                """,
                token_hash,
            )
            return dict(row) if row else None

    async def revoke_refresh_session(self, token_hash: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE auth_refresh_sessions
                SET revoked_at = NOW()
                WHERE token_hash = $1 AND revoked_at IS NULL
                """,
                token_hash,
            )

    async def revoke_all_refresh_sessions(self, user_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE auth_refresh_sessions
                SET revoked_at = NOW()
                WHERE user_id = $1 AND revoked_at IS NULL
                """,
                user_id,
            )

    
    async def create_session(
        self,
        user_id: int,
        session_type: str,
        status: str = "active",
        context_files: Optional[List[str]] = None,
        display_title: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Создать новую сессию"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                INSERT INTO sessions (user_id, session_type, status, context_files, display_title)
                VALUES ($1, $2, $3, $4, $5)
                RETURNING *
            """, user_id, session_type, status, context_files or [], display_title)
            return dict(row)
    
    async def get_session(self, session_id: int) -> Optional[Dict[str, Any]]:
        """Получить сессию по ID"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT * FROM sessions WHERE id = $1
            """, session_id)
            return dict(row) if row else None
    
    async def get_active_session(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Telegram focus if set. App users do not fall through to another active chat."""
        focused_id = await self.get_telegram_active_session_id(user_id)
        if focused_id:
            session = await self.get_session(focused_id)
            if (
                session
                and int(session["user_id"]) == int(user_id)
                and str(session.get("status")) == "active"
            ):
                return session
        user = await self.get_user_by_id(user_id)
        if user and user.get("login"):
            return None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT * FROM sessions 
                WHERE user_id = $1 AND status = 'active'
                ORDER BY created_at DESC
                LIMIT 1
            """, user_id)
            return dict(row) if row else None
    
    async def get_user_sessions(
        self,
        user_id: int,
        limit: Optional[int] = None,
        status: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Получить список сессий пользователя"""
        async with self.pool.acquire() as conn:
            query = "SELECT * FROM sessions WHERE user_id = $1"
            params = [user_id]
            
            if status:
                query += " AND status = $2"
                params.append(status)
            
            query += " ORDER BY created_at DESC"
            
            if limit:
                query += f" LIMIT {limit}"
            
            rows = await conn.fetch(query, *params)
            return [dict(row) for row in rows]

    async def count_user_sessions(
        self,
        user_id: int,
        *,
        status: Optional[str] = None,
        exclude_deleted: bool = True,
    ) -> int:
        async with self.pool.acquire() as conn:
            clauses = ["user_id = $1"]
            params: List[Any] = [user_id]
            if status:
                clauses.append(f"status = ${len(params) + 1}")
                params.append(status)
            elif exclude_deleted:
                clauses.append("status NOT IN ('deleted', 'archived')")
            row = await conn.fetchrow(
                f"SELECT COUNT(*)::int AS cnt FROM sessions WHERE {' AND '.join(clauses)}",
                *params,
            )
            return int(row["cnt"]) if row else 0

    async def get_user_sessions_with_counts(
        self,
        user_id: int,
        *,
        limit: Optional[int] = None,
        offset: int = 0,
        status: Optional[str] = None,
        exclude_deleted: bool = True,
    ) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            clauses = ["s.user_id = $1"]
            params: List[Any] = [user_id]
            if status:
                clauses.append(f"s.status = ${len(params) + 1}")
                params.append(status)
            elif exclude_deleted:
                clauses.append("s.status NOT IN ('deleted', 'archived')")
            query = f"""
                SELECT s.*, COALESCE(c.cnt, 0)::int AS message_count
                FROM sessions s
                LEFT JOIN (
                    SELECT session_id, COUNT(*)::int AS cnt
                    FROM messages
                    GROUP BY session_id
                ) c ON c.session_id = s.id
                WHERE {' AND '.join(clauses)}
                ORDER BY s.updated_at DESC NULLS LAST, s.created_at DESC
            """
            if limit is not None:
                query += f" LIMIT ${len(params) + 1}"
                params.append(int(limit))
                query += f" OFFSET ${len(params) + 1}"
                params.append(max(0, int(offset)))
            elif offset:
                query += f" OFFSET ${len(params) + 1}"
                params.append(max(0, int(offset)))
            rows = await conn.fetch(query, *params)
            return [dict(row) for row in rows]

    async def count_session_messages(self, session_id: int) -> int:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT COUNT(*)::int AS cnt FROM messages WHERE session_id = $1",
                session_id,
            )
            return int(row["cnt"]) if row else 0

    async def search_user_sessions_with_counts(
        self,
        user_id: int,
        query: str,
        *,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        needle = (query or "").strip()
        if not needle:
            return []
        async with self.pool.acquire() as conn:
            try:
                search_id = int(needle.lstrip("#"))
            except ValueError:
                search_id = None
            if search_id is not None:
                row = await conn.fetchrow(
                    """
                    SELECT s.*, COALESCE(c.cnt, 0)::int AS message_count
                    FROM sessions s
                    LEFT JOIN (
                        SELECT session_id, COUNT(*)::int AS cnt
                        FROM messages
                        GROUP BY session_id
                    ) c ON c.session_id = s.id
                    WHERE s.user_id = $1 AND s.id = $2 AND s.status NOT IN ('deleted', 'archived')
                    """,
                    user_id,
                    search_id,
                )
                return [dict(row)] if row else []

            like = f"%{needle.lower()}%"
            rows = await conn.fetch(
                """
                SELECT s.*, COALESCE(c.cnt, 0)::int AS message_count
                FROM sessions s
                LEFT JOIN (
                    SELECT session_id, COUNT(*)::int AS cnt
                    FROM messages
                    GROUP BY session_id
                ) c ON c.session_id = s.id
                WHERE s.user_id = $1
                  AND s.status NOT IN ('deleted', 'archived')
                  AND (
                    LOWER(COALESCE(s.display_title, '')) LIKE $2
                    OR EXISTS (
                        SELECT 1 FROM messages m
                        WHERE m.session_id = s.id AND LOWER(m.content) LIKE $2
                    )
                  )
                ORDER BY s.updated_at DESC NULLS LAST, s.created_at DESC
                LIMIT $3
                """,
                user_id,
                like,
                int(limit),
            )
            return [dict(row) for row in rows]
    
    async def update_session(
        self,
        session_id: int,
        status: Optional[str] = None,
        context_files: Optional[List[str]] = None,
        cursor_chat_id: Optional[str] = None,
        display_title: Optional[str] = None,
    ) -> None:
        """Обновить сессию"""
        updates = []
        params = []
        param_num = 1
        
        if status:
            updates.append(f"status = ${param_num}")
            params.append(status)
            param_num += 1
        
        if context_files is not None:
            updates.append(f"context_files = ${param_num}")
            params.append(context_files)
            param_num += 1
        
        if cursor_chat_id is not None:
            updates.append(f"cursor_chat_id = ${param_num}")
            # Пустая строка означает сброс cursor_chat_id
            params.append(cursor_chat_id if cursor_chat_id else None)
            param_num += 1
        
        if display_title is not None:
            updates.append(f"display_title = ${param_num}")
            params.append(display_title)
            param_num += 1
        
        updates.append(f"updated_at = NOW()")
        params.append(session_id)
        
        async with self.pool.acquire() as conn:
            await conn.execute(f"""
                UPDATE sessions 
                SET {', '.join(updates)}
                WHERE id = ${param_num}
            """, *params)
    
    async def add_message(
        self,
        session_id: int,
        role: str,
        content: str,
        client_message_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Добавить сообщение в сессию"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                INSERT INTO messages (session_id, role, content, client_message_id)
                VALUES ($1, $2, $3, $4)
                RETURNING id, session_id, role, content, created_at, structured_ui, client_message_id
            """, session_id, role, content, client_message_id)
            await conn.execute(
                "UPDATE sessions SET updated_at = NOW() WHERE id = $1",
                session_id,
            )
            return self._message_row_to_dict(row)

    async def get_message_by_client_id(
        self,
        session_id: int,
        client_message_id: str,
    ) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT * FROM messages
                WHERE session_id = $1 AND client_message_id = $2
                LIMIT 1
                """,
                session_id,
                client_message_id,
            )
            return self._message_row_to_dict(row) if row else None
    
    async def set_message_structured_ui(
        self,
        message_id: int,
        structured_ui: Dict[str, Any],
    ) -> None:
        payload = json.dumps(structured_ui, ensure_ascii=False, separators=(",", ":"))
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE messages SET structured_ui = $1 WHERE id = $2",
                payload,
                message_id,
            )
    
    async def get_session_messages(
        self,
        session_id: int,
        limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Получить историю сообщений сессии"""
        async with self.pool.acquire() as conn:
            query = "SELECT * FROM messages WHERE session_id = $1 ORDER BY created_at ASC"
            if limit:
                query += f" LIMIT {limit}"
            rows = await conn.fetch(query, session_id)
            return [self._message_row_to_dict(row) for row in rows]

    def _message_row_to_dict(self, row: Any) -> Dict[str, Any]:
        payload = dict(row)
        raw = payload.get("structured_ui")
        if isinstance(raw, str) and raw.strip():
            try:
                payload["structured_ui"] = json.loads(raw)
            except json.JSONDecodeError:
                pass
        meta_raw = payload.pop("metadata_json", None)
        if isinstance(meta_raw, str) and meta_raw.strip():
            try:
                payload["metadata"] = json.loads(meta_raw)
            except json.JSONDecodeError:
                pass
        elif isinstance(meta_raw, dict):
            payload["metadata"] = meta_raw
        return payload

    async def get_session_messages_window(
        self,
        session_id: int,
        *,
        limit: int,
        before_id: Optional[int] = None,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        async with self.pool.acquire() as conn:
            total = await conn.fetchval(
                "SELECT COUNT(*) FROM messages WHERE session_id = $1",
                session_id,
            )
            total = int(total or 0)

            if before_id is not None:
                rows = await conn.fetch(
                    """
                    SELECT * FROM messages
                    WHERE session_id = $1 AND id < $2
                    ORDER BY id DESC LIMIT $3
                    """,
                    session_id,
                    before_id,
                    limit,
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM messages
                    WHERE session_id = $1
                    ORDER BY id DESC LIMIT $2
                    """,
                    session_id,
                    limit,
                )
            messages = [self._message_row_to_dict(row) for row in reversed(rows)]

            has_more = False
            if messages:
                oldest_id = messages[0]["id"]
                older_count = await conn.fetchval(
                    "SELECT COUNT(*) FROM messages WHERE session_id = $1 AND id < $2",
                    session_id,
                    oldest_id,
                )
                has_more = int(older_count or 0) > 0

            return messages, total, has_more
    
    async def add_attachment(
        self,
        session_id: int,
        message_id: Optional[int],
        file_type: str,
        file_id: str,
        file_path: Optional[str] = None,
        file_name: Optional[str] = None,
        file_size: Optional[int] = None
    ) -> Dict[str, Any]:
        """Добавить вложение"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                INSERT INTO attachments 
                (session_id, message_id, file_type, file_id, file_path, file_name, file_size)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING id, session_id, message_id, file_type, file_id, file_path, 
                          file_name, file_size, created_at
            """, session_id, message_id, file_type, file_id, file_path, file_name, file_size)
            return dict(row)
    
    async def get_session_attachments(self, session_id: int) -> List[Dict[str, Any]]:
        """Получить вложения сессии"""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM attachments WHERE session_id = $1 ORDER BY created_at ASC
            """, session_id)
            return [dict(row) for row in rows]
    
    async def add_transcription(
        self,
        attachment_id: int,
        text: str,
        language: Optional[str] = None
    ) -> Dict[str, Any]:
        """Добавить транскрипцию"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                INSERT INTO transcriptions (attachment_id, text, language)
                VALUES ($1, $2, $3)
                RETURNING id, attachment_id, text, language, created_at
            """, attachment_id, text, language)
            return dict(row)
    
    async def get_last_voice_attachment(
        self,
        user_id: int
    ) -> Optional[Dict[str, Any]]:
        """Получить последнее голосовое сообщение пользователя"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT a.id, a.session_id, a.message_id, a.file_type, a.file_id, 
                       a.file_path, a.file_name, a.file_size, a.created_at
                FROM attachments a
                JOIN sessions s ON a.session_id = s.id
                WHERE s.user_id = $1 AND a.file_type = 'voice'
                ORDER BY a.created_at DESC
                LIMIT 1
            """, user_id)
            return dict(row) if row else None
    
    async def get_transcription(
        self,
        attachment_id: int
    ) -> Optional[Dict[str, Any]]:
        """Получить транскрипцию по ID вложения"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT id, attachment_id, text, language, created_at
                FROM transcriptions WHERE attachment_id = $1
                ORDER BY created_at DESC
                LIMIT 1
            """, attachment_id)
            return dict(row) if row else None
    
    async def log_file_change(
        self,
        session_id: int,
        file_path: str,
        change_type: str,
        old_content: Optional[str] = None,
        new_content: Optional[str] = None,
        file_hash: Optional[str] = None
    ) -> Dict[str, Any]:
        """Залогировать изменение файла"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                INSERT INTO file_changes 
                (session_id, file_path, change_type, old_content, new_content, file_hash)
                VALUES ($1, $2, $3, $4, $5, $6)
                RETURNING id, session_id, file_path, change_type, old_content, 
                          new_content, file_hash, created_at
            """, session_id, file_path, change_type, old_content, new_content, file_hash)
            return dict(row)
    
    async def get_file_changes(
        self,
        session_id: Optional[int] = None,
        file_path: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Получить историю изменений файлов"""
        conditions = []
        params = []
        param_num = 1
        
        if session_id:
            conditions.append(f"session_id = ${param_num}")
            params.append(session_id)
            param_num += 1
        
        if file_path:
            conditions.append(f"file_path = ${param_num}")
            params.append(file_path)
            param_num += 1
        
        where_clause = " AND ".join(conditions) if conditions else "1=1"
        
        # Do not pull JPEG/audio/etc bodies into chat enrichment (legacy rows can be ~500KB each).
        binary_path_sql = (
            r"lower(file_path) ~ "
            r"'\.(jpe?g|png|gif|webp|heic|heif|bmp|tif|tiff|ico|pdf|zip|gz|tgz|7z|rar|"
            r"mp3|m4a|aac|ogg|wav|flac|mp4|mov|mkv|webm|avi)$'"
        )
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                f"""
                SELECT
                    id, session_id, file_path, change_type, file_hash, created_at,
                    CASE WHEN {binary_path_sql} THEN NULL ELSE old_content END AS old_content,
                    CASE WHEN {binary_path_sql} THEN NULL ELSE new_content END AS new_content
                FROM file_changes
                WHERE {where_clause}
                ORDER BY created_at DESC
                """,
                *params,
            )
            return [dict(row) for row in rows]
    
    async def get_file_change(self, change_id: int) -> Optional[Dict[str, Any]]:
        """Получить конкретное изменение"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT * FROM file_changes WHERE id = $1
            """, change_id)
            return dict(row) if row else None
    
    async def is_user_allowed(self, telegram_id: int) -> bool:
        """Проверить, разрешен ли доступ пользователю"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT is_allowed FROM users WHERE telegram_id = $1
            """, telegram_id)
            return row['is_allowed'] if row else False
    
    async def is_user_admin(self, telegram_id: int) -> bool:
        """Проверить, является ли пользователь администратором"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT is_admin, role FROM users WHERE telegram_id = $1
            """, telegram_id)
            if not row:
                return False
            return bool(row["is_admin"]) or row["role"] == "admin"
    
    async def allow_user(self, telegram_id: int) -> None:
        """Разрешить доступ пользователю"""
        async with self.pool.acquire() as conn:
            # Создать пользователя, если его нет
            await conn.execute("""
                INSERT INTO users (telegram_id, is_allowed)
                VALUES ($1, TRUE)
                ON CONFLICT (telegram_id) 
                DO UPDATE SET is_allowed = TRUE
            """, telegram_id)
    
    async def disallow_user(self, telegram_id: int) -> None:
        """Запретить доступ пользователю"""
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE users SET is_allowed = FALSE WHERE telegram_id = $1
            """, telegram_id)
    
    async def set_user_admin(self, telegram_id: int, is_admin: bool) -> None:
        """Установить права администратора пользователю"""
        async with self.pool.acquire() as conn:
            # Создать пользователя, если его нет, и установить права
            await conn.execute("""
                INSERT INTO users (telegram_id, is_admin, is_allowed)
                VALUES ($1, $2, TRUE)
                ON CONFLICT (telegram_id) 
                DO UPDATE SET is_admin = $2, is_allowed = TRUE
            """, telegram_id, is_admin)
    
    async def get_allowed_users(self) -> List[Dict[str, Any]]:
        """Получить список всех разрешенных пользователей"""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT id, telegram_id, username, is_allowed, is_admin, created_at
                FROM users
                WHERE is_allowed = TRUE
                ORDER BY created_at DESC
            """)
            return [dict(row) for row in rows]

    async def upsert_user_device(
        self,
        user_id: int,
        device_token: str,
        platform: str,
        apns_environment: str,
        app_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO user_devices
                    (user_id, device_token, platform, apns_environment, app_version, updated_at)
                VALUES ($1, $2, $3, $4, $5, NOW())
                ON CONFLICT (user_id, device_token)
                DO UPDATE SET
                    platform = EXCLUDED.platform,
                    apns_environment = EXCLUDED.apns_environment,
                    app_version = EXCLUDED.app_version,
                    updated_at = NOW()
                RETURNING id, user_id, device_token, platform, apns_environment, app_version, updated_at
                """,
                user_id,
                device_token,
                platform,
                apns_environment,
                app_version,
            )
            return dict(row)

    async def delete_user_device(self, user_id: int, device_token: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM user_devices WHERE user_id = $1 AND device_token = $2",
                user_id,
                device_token,
            )

    async def list_user_devices(self, user_id: int) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, user_id, device_token, platform, apns_environment, app_version, updated_at
                FROM user_devices
                WHERE user_id = $1
                ORDER BY updated_at DESC
                """,
                user_id,
            )
            return [dict(row) for row in rows]

    async def get_user_health_data_relative(self, user_id: int) -> str:
        from kb_app_api.health_paths import DEFAULT_HEALTH_DATA_RELATIVE

        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT health_data_relative FROM users WHERE id = $1",
                user_id,
            )
            if not row or not row["health_data_relative"]:
                return DEFAULT_HEALTH_DATA_RELATIVE
            return str(row["health_data_relative"])

    async def set_user_health_data_relative(self, user_id: int, health_data_relative: str) -> str:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE users SET health_data_relative = $1 WHERE id = $2",
                health_data_relative,
                user_id,
            )
        return health_data_relative

    async def get_user_stt_provider(self, user_id: int) -> str:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT stt_provider FROM users WHERE id = $1",
                user_id,
            )
            if not row or not row["stt_provider"]:
                return "auto"
            return str(row["stt_provider"])

    async def set_user_stt_provider(self, user_id: int, stt_provider: str) -> str:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE users SET stt_provider = $1 WHERE id = $2",
                stt_provider,
                user_id,
            )
        return stt_provider

    async def create_session_share(
        self,
        session_id: int,
        token_hash: str,
        expires_at: Optional[Union[str, datetime]],
    ) -> Dict[str, Any]:
        expires_value: Optional[datetime]
        if expires_at is None:
            expires_value = None
        elif isinstance(expires_at, datetime):
            expires_value = expires_at
        else:
            expires_value = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))

        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE session_shares
                SET revoked_at = NOW()
                WHERE session_id = $1 AND revoked_at IS NULL
                """,
                session_id,
            )
            row = await conn.fetchrow(
                """
                INSERT INTO session_shares (session_id, token_hash, expires_at)
                VALUES ($1, $2, $3)
                RETURNING id, session_id, token_hash, created_at, expires_at, revoked_at
                """,
                session_id,
                token_hash,
                expires_value,
            )
            return dict(row)

    async def revoke_session_shares(self, session_id: int) -> int:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE session_shares
                SET revoked_at = NOW()
                WHERE session_id = $1 AND revoked_at IS NULL
                """,
                session_id,
            )
            # asyncpg: "UPDATE N"
            try:
                return int(str(result).split()[-1])
            except (TypeError, ValueError, IndexError):
                return 0

    async def get_active_share_by_token_hash(self, token_hash: str) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, session_id, token_hash, created_at, expires_at, revoked_at
                FROM session_shares
                WHERE token_hash = $1
                  AND revoked_at IS NULL
                  AND (expires_at IS NULL OR expires_at > NOW())
                """,
                token_hash,
            )
            return dict(row) if row else None

