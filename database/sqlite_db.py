"""
Реализация работы с SQLite (для локальной разработки)
"""
import aiosqlite
import json
from datetime import datetime
from typing import Optional, List, Dict, Any
from .base import DatabaseInterface
from config import config

_BINDING_SELECT = """
    id, user_id, provider, label, remote_root, local_subdir,
    credentials_enc, status, meta, created_at, updated_at
"""

_SQLITE_NEXTCLOUD_BINDING_BACKFILL = """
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
        WHEN nc_app_password_enc IS NOT NULL AND nc_app_password_enc != ''
        THEN 'active' ELSE 'disabled'
    END,
    '{"layout":"vault-root"}'
FROM users
WHERE (nextcloud_username IS NOT NULL AND nextcloud_username != '')
   OR (nc_app_password_enc IS NOT NULL AND nc_app_password_enc != '')
ON CONFLICT(user_id, provider) DO NOTHING
"""

_SQLITE_NEXTCLOUD_BINDING_UPSERT = """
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
        WHEN nc_app_password_enc IS NOT NULL AND nc_app_password_enc != ''
        THEN 'active' ELSE 'disabled'
    END,
    '{"layout":"vault-root"}',
    CURRENT_TIMESTAMP
FROM users
WHERE id = ?
ON CONFLICT(user_id, provider) DO UPDATE SET
    remote_root = excluded.remote_root,
    credentials_enc = excluded.credentials_enc,
    status = excluded.status,
    updated_at = CURRENT_TIMESTAMP
"""


class SQLiteDatabase(DatabaseInterface):
    """Реализация работы с SQLite"""
    
    def __init__(self):
        self.db_path: str = config.DB_FILE or "bot.db"
    
    async def connect(self) -> None:
        """Подключение к базе данных (для SQLite не требуется)"""
        pass
    
    async def close(self) -> None:
        """Закрытие соединения (для SQLite не требуется)"""
        pass
    
    async def init_db(self) -> None:
        """Инициализация базы данных"""
        async with aiosqlite.connect(self.db_path) as db:
            # Создание таблиц
            await db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER UNIQUE NOT NULL,
                    username TEXT,
                    is_allowed INTEGER DEFAULT 0,
                    is_admin INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Миграция: добавить поля is_allowed и is_admin, если их нет
            cursor = await db.execute("PRAGMA table_info(users)")
            columns = {row[1] for row in await cursor.fetchall()}
            
            if 'is_allowed' not in columns:
                await db.execute("ALTER TABLE users ADD COLUMN is_allowed INTEGER DEFAULT 0")
            
            if 'is_admin' not in columns:
                await db.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0")

            if 'health_data_relative' not in columns:
                await db.execute(
                    "ALTER TABLE users ADD COLUMN health_data_relative TEXT DEFAULT 'HealthData'"
                )

            if 'stt_provider' not in columns:
                await db.execute(
                    "ALTER TABLE users ADD COLUMN stt_provider TEXT DEFAULT 'auto'"
                )
            
            await db.commit()
            
            await db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER REFERENCES users(id),
                    session_type TEXT NOT NULL,
                    status TEXT DEFAULT 'active',
                    context_files TEXT,
                    cursor_chat_id TEXT,
                    display_title TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Миграция: добавить поле cursor_chat_id, если его нет
            cursor = await db.execute("PRAGMA table_info(sessions)")
            session_columns = {row[1] for row in await cursor.fetchall()}
            
            if 'cursor_chat_id' not in session_columns:
                await db.execute("ALTER TABLE sessions ADD COLUMN cursor_chat_id TEXT")
            
            if 'display_title' not in session_columns:
                await db.execute("ALTER TABLE sessions ADD COLUMN display_title TEXT")
            
            await db.commit()
            
            await db.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER REFERENCES sessions(id),
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            cursor = await db.execute("PRAGMA table_info(messages)")
            message_columns = {row[1] for row in await cursor.fetchall()}
            if "structured_ui" not in message_columns:
                await db.execute("ALTER TABLE messages ADD COLUMN structured_ui TEXT")
            if "client_message_id" not in message_columns:
                await db.execute(
                    "ALTER TABLE messages ADD COLUMN client_message_id TEXT"
                )
            await db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_session_client_msg
                ON messages (session_id, client_message_id)
                WHERE client_message_id IS NOT NULL
            """)
            
            await db.execute("""
                CREATE TABLE IF NOT EXISTS attachments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER REFERENCES sessions(id),
                    message_id INTEGER REFERENCES messages(id),
                    file_type TEXT NOT NULL,
                    file_id TEXT NOT NULL,
                    file_path TEXT,
                    file_name TEXT,
                    file_size INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            await db.execute("""
                CREATE TABLE IF NOT EXISTS transcriptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    attachment_id INTEGER REFERENCES attachments(id),
                    text TEXT NOT NULL,
                    language TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            await db.execute("""
                CREATE TABLE IF NOT EXISTS file_changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER REFERENCES sessions(id),
                    file_path TEXT NOT NULL,
                    change_type TEXT NOT NULL,
                    old_content TEXT,
                    new_content TEXT,
                    file_hash TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Создание индексов
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_file_changes_session 
                ON file_changes(session_id)
            """)
            
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_file_changes_path 
                ON file_changes(file_path)
            """)
            
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_file_changes_created 
                ON file_changes(created_at)
            """)

            await db.execute("""
                CREATE TABLE IF NOT EXISTS user_devices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    device_token TEXT NOT NULL,
                    platform TEXT NOT NULL DEFAULT 'ios',
                    apns_environment TEXT NOT NULL DEFAULT 'production',
                    app_version TEXT,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (user_id, device_token)
                )
            """)

            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_user_devices_user_id
                ON user_devices(user_id)
            """)

            await db.execute("""
                CREATE TABLE IF NOT EXISTS query_jobs (
                    id TEXT PRIMARY KEY,
                    session_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    telegram_user_id INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    query_text TEXT NOT NULL DEFAULT '',
                    use_knowledge_base INTEGER NOT NULL DEFAULT 1,
                    allow_structured_ui INTEGER NOT NULL DEFAULT 0,
                    attached_files_json TEXT,
                    error_message TEXT,
                    assistant_message_id INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    started_at TIMESTAMP,
                    finished_at TIMESTAMP,
                    heartbeat_at TIMESTAMP
                )
            """)
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_query_jobs_status_created
                ON query_jobs(status, created_at)
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS query_job_events (
                    job_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    payload TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (job_id, seq)
                )
            """)

            await db.execute("""
                CREATE TABLE IF NOT EXISTS session_shares (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP,
                    revoked_at TIMESTAMP
                )
            """)
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_session_shares_session
                ON session_shares(session_id)
            """)

            cursor = await db.execute("PRAGMA table_info(users)")
            user_columns = {row[1] for row in await cursor.fetchall()}
            for col, decl in (
                ("login", "TEXT"),
                ("password_hash", "TEXT"),
                ("email", "TEXT"),
                ("role", "TEXT DEFAULT 'user'"),
                ("must_change_password", "INTEGER DEFAULT 0"),
                ("signup_source", "TEXT"),
                ("nextcloud_username", "TEXT"),
                ("vault_root_relative", "TEXT"),
                ("quota_bytes", "INTEGER"),
                ("cursor_isolation", "TEXT DEFAULT 'strict'"),
                ("nc_app_password_enc", "TEXT"),
                ("kb_folder", "TEXT DEFAULT '/'"),
            ):
                if col not in user_columns:
                    await db.execute(f"ALTER TABLE users ADD COLUMN {col} {decl}")
            await db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_users_login
                ON users (login) WHERE login IS NOT NULL
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS auth_refresh_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP NOT NULL,
                    revoked_at TIMESTAMP
                )
            """)
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_auth_refresh_user
                ON auth_refresh_sessions(user_id)
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS user_storage_bindings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    provider TEXT NOT NULL,
                    label TEXT,
                    remote_root TEXT NOT NULL DEFAULT '/',
                    local_subdir TEXT NOT NULL DEFAULT '',
                    credentials_enc TEXT,
                    status TEXT NOT NULL DEFAULT 'active',
                    meta TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_id, provider)
                )
            """)
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_storage_bindings_user
                ON user_storage_bindings(user_id)
            """)
            await db.execute(_SQLITE_NEXTCLOUD_BINDING_BACKFILL)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS telegram_link_tokens (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    purpose TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_at TEXT
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS telegram_channel_state (
                    user_id INTEGER PRIMARY KEY,
                    active_session_id INTEGER
                )
            """)

            await db.commit()

    def _row_to_user(self, row: Any) -> Dict[str, Any]:
        # Flexible by index after SELECT list below
        return {
            "id": row[0],
            "telegram_id": row[1],
            "username": row[2],
            "is_allowed": bool(row[3]),
            "is_admin": bool(row[4]),
            "created_at": row[5],
            "login": row[6],
            "password_hash": row[7],
            "email": row[8],
            "role": row[9] or "user",
            "must_change_password": bool(row[10]) if row[10] is not None else False,
            "signup_source": row[11],
            "nextcloud_username": row[12],
            "vault_root_relative": row[13],
            "quota_bytes": row[14],
            "cursor_isolation": row[15] or "strict",
            "health_data_relative": row[16] if len(row) > 16 else "HealthData",
            "nc_app_password_enc": row[17] if len(row) > 17 else None,
            "kb_folder": (row[18] if len(row) > 18 and row[18] else "/") or "/",
        }

    _USER_SELECT = """
        id, telegram_id, username, is_allowed, is_admin, created_at,
        login, password_hash, email, role, must_change_password, signup_source,
        nextcloud_username, vault_root_relative, quota_bytes, cursor_isolation,
        health_data_relative, nc_app_password_enc, kb_folder
    """
    
    async def ensure_user(self, telegram_id: int, username: Optional[str] = None) -> Dict[str, Any]:
        """Создать или обновить пользователя"""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("""
                INSERT OR IGNORE INTO users (telegram_id, username)
                VALUES (?, ?)
            """, (telegram_id, username))
            if username:
                await db.execute("""
                    UPDATE users SET username = ? WHERE telegram_id = ?
                """, (username, telegram_id))
            await db.commit()
            cursor = await db.execute(
                f"SELECT {self._USER_SELECT} FROM users WHERE telegram_id = ?",
                (telegram_id,),
            )
            row = await cursor.fetchone()
            return self._row_to_user(row)

    async def get_user_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                f"SELECT {self._USER_SELECT} FROM users WHERE id = ?",
                (user_id,),
            )
            row = await cursor.fetchone()
            return self._row_to_user(row) if row else None

    async def get_user_by_telegram_id(self, telegram_id: int) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                f"SELECT {self._USER_SELECT} FROM users WHERE telegram_id = ?",
                (telegram_id,),
            )
            row = await cursor.fetchone()
            return self._row_to_user(row) if row else None

    async def set_user_telegram_identity(
        self,
        user_id: int,
        telegram_id: int,
        username: Optional[str] = None,
    ) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                UPDATE users
                SET telegram_id = ?, username = COALESCE(?, username), is_allowed = 1
                WHERE id = ?
                """,
                (telegram_id, username, user_id),
            )
            await db.commit()

    async def clear_user_telegram_identity(self, user_id: int) -> None:
        """SQLite telegram_id is NOT NULL — park a synthetic id so the real one is free."""
        synthetic = -(10**12 + int(user_id))
        async with aiosqlite.connect(self.db_path) as db:
            for _ in range(5):
                try:
                    await db.execute(
                        "UPDATE users SET telegram_id = ? WHERE id = ?",
                        (synthetic, user_id),
                    )
                    await db.execute(
                        "DELETE FROM telegram_channel_state WHERE user_id = ?",
                        (user_id,),
                    )
                    await db.commit()
                    return
                except Exception:
                    synthetic -= 1
            raise RuntimeError("could not clear telegram_id")

    async def insert_telegram_link_token(
        self,
        token: str,
        user_id: int,
        purpose: str,
        expires_at: str,
    ) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO telegram_link_tokens (token, user_id, purpose, expires_at)
                VALUES (?, ?, ?, ?)
                """,
                (token, user_id, purpose, expires_at),
            )
            await db.commit()

    async def get_telegram_link_token(self, token: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT token, user_id, purpose, expires_at, used_at
                FROM telegram_link_tokens WHERE token = ?
                """,
                (token,),
            )
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "token": row[0],
                "user_id": row[1],
                "purpose": row[2],
                "expires_at": row[3],
                "used_at": row[4],
            }

    async def mark_telegram_link_token_used(self, token: str, used_at: str) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE telegram_link_tokens SET used_at = ? WHERE token = ?",
                (used_at, token),
            )
            await db.commit()

    async def get_telegram_active_session_id(self, user_id: int) -> Optional[int]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT active_session_id FROM telegram_channel_state WHERE user_id = ?",
                (user_id,),
            )
            row = await cursor.fetchone()
            if not row or row[0] is None:
                return None
            return int(row[0])

    async def set_telegram_active_session_id(
        self, user_id: int, session_id: Optional[int]
    ) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            if session_id is None:
                await db.execute(
                    "DELETE FROM telegram_channel_state WHERE user_id = ?",
                    (user_id,),
                )
            else:
                await db.execute(
                    """
                    INSERT INTO telegram_channel_state (user_id, active_session_id)
                    VALUES (?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET active_session_id = excluded.active_session_id
                    """,
                    (user_id, session_id),
                )
            await db.commit()

    async def get_user_by_login(self, login: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                f"SELECT {self._USER_SELECT} FROM users WHERE lower(login) = lower(?)",
                (login,),
            )
            row = await cursor.fetchone()
            return self._row_to_user(row) if row else None

    async def count_login_users(self) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT COUNT(*) FROM users WHERE login IS NOT NULL"
            )
            row = await cursor.fetchone()
            return int(row[0] if row else 0)

    async def list_app_users(self, *, limit: int = 200, offset: int = 0) -> List[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                f"""
                SELECT {self._USER_SELECT}
                FROM users
                WHERE login IS NOT NULL
                ORDER BY id ASC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            )
            rows = await cursor.fetchall()
            return [self._row_to_user(r) for r in rows]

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
        async with aiosqlite.connect(self.db_path) as db:
            # fetch current then patch
            cur = {
                "is_allowed": user.get("is_allowed"),
                "cursor_isolation": user.get("cursor_isolation"),
                "quota_bytes": user.get("quota_bytes"),
                "role": user.get("role"),
                "is_admin": user.get("is_admin"),
                "email": user.get("email"),
            }
            if is_allowed is not None:
                cur["is_allowed"] = is_allowed
            if cursor_isolation is not None:
                cur["cursor_isolation"] = cursor_isolation
            if quota_bytes is not None:
                cur["quota_bytes"] = quota_bytes
            if role is not None:
                cur["role"] = role
            if is_admin is not None:
                cur["is_admin"] = is_admin
            if email is not None:
                cur["email"] = email
            await db.execute(
                """
                UPDATE users SET
                    is_allowed = ?, cursor_isolation = ?, quota_bytes = ?,
                    role = ?, is_admin = ?, email = ?
                WHERE id = ?
                """,
                (
                    1 if cur["is_allowed"] else 0,
                    cur["cursor_isolation"],
                    cur["quota_bytes"],
                    cur["role"],
                    1 if cur["is_admin"] else 0,
                    cur["email"],
                    user_id,
                ),
            )
            await db.commit()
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
        # SQLite users.telegram_id stays NOT NULL — synthetic negative id for app accounts.
        # Unary minus binds tighter than %, so (-n) % m would be positive. Keep the sign.
        synthetic = -((abs(hash(login)) % (10**12)) or 1)
        async with aiosqlite.connect(self.db_path) as db:
            # collide retry
            for _ in range(5):
                try:
                    await db.execute(
                        """
                        INSERT INTO users (
                            telegram_id, username, login, password_hash, email, role,
                            must_change_password, signup_source, nextcloud_username,
                            vault_root_relative, quota_bytes, cursor_isolation,
                            is_allowed, is_admin, kb_folder
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, '/')
                        """,
                        (
                            synthetic,
                            login,
                            login,
                            password_hash,
                            email,
                            role,
                            1 if must_change_password else 0,
                            signup_source,
                            nextcloud_username or login,
                            vault_root_relative,
                            quota_bytes,
                            cursor_isolation,
                            1 if is_admin else 0,
                        ),
                    )
                    await db.commit()
                    break
                except Exception:
                    synthetic -= 1
            else:
                raise RuntimeError("could not allocate synthetic telegram_id")
            cursor = await db.execute(
                f"SELECT {self._USER_SELECT} FROM users WHERE login = ?",
                (login,),
            )
            row = await cursor.fetchone()
            user = self._row_to_user(row)
            await self._upsert_nextcloud_binding_on(db, int(user["id"]))
            await db.commit()
            return user

    async def update_user_password(
        self, user_id: int, password_hash: str, *, must_change_password: bool = False
    ) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                UPDATE users SET password_hash = ?, must_change_password = ?
                WHERE id = ?
                """,
                (password_hash, 1 if must_change_password else 0, user_id),
            )
            await db.commit()

    async def set_user_nc_app_password_enc(
        self, user_id: int, nc_app_password_enc: Optional[str]
    ) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE users SET nc_app_password_enc = ? WHERE id = ?",
                (nc_app_password_enc, user_id),
            )
            await self._upsert_nextcloud_binding_on(db, user_id)
            await db.commit()

    async def set_user_kb_folder(self, user_id: int, kb_folder: str) -> str:
        folder = kb_folder or "/"
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE users SET kb_folder = ? WHERE id = ?",
                (folder, user_id),
            )
            await self._upsert_nextcloud_binding_on(db, user_id)
            await db.commit()
        return folder

    async def _upsert_nextcloud_binding_on(self, db: Any, user_id: int) -> None:
        await db.execute(_SQLITE_NEXTCLOUD_BINDING_UPSERT, (user_id,))

    async def backfill_nextcloud_bindings(self) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(_SQLITE_NEXTCLOUD_BINDING_BACKFILL)
            await db.commit()

    async def list_storage_bindings(self, user_id: int) -> List[Dict[str, Any]]:
        from kb_app_api.storage.bindings import binding_from_sequence

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                f"""
                SELECT {_BINDING_SELECT}
                FROM user_storage_bindings
                WHERE user_id = ?
                ORDER BY id
                """,
                (user_id,),
            )
            rows = await cursor.fetchall()
        return [binding_from_sequence(tuple(row)) for row in rows]

    async def create_refresh_session(
        self, user_id: int, token_hash: str, expires_at: datetime
    ) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO auth_refresh_sessions (user_id, token_hash, expires_at)
                VALUES (?, ?, ?)
                """,
                (user_id, token_hash, expires_at.isoformat()),
            )
            await db.commit()

    async def get_refresh_session(self, token_hash: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT id, user_id, token_hash, created_at, expires_at, revoked_at
                FROM auth_refresh_sessions WHERE token_hash = ?
                """,
                (token_hash,),
            )
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "user_id": row[1],
                "token_hash": row[2],
                "created_at": row[3],
                "expires_at": row[4],
                "revoked_at": row[5],
            }

    async def revoke_refresh_session(self, token_hash: str) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                UPDATE auth_refresh_sessions
                SET revoked_at = CURRENT_TIMESTAMP
                WHERE token_hash = ? AND revoked_at IS NULL
                """,
                (token_hash,),
            )
            await db.commit()

    async def revoke_all_refresh_sessions(self, user_id: int) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                UPDATE auth_refresh_sessions
                SET revoked_at = CURRENT_TIMESTAMP
                WHERE user_id = ? AND revoked_at IS NULL
                """,
                (user_id,),
            )
            await db.commit()
    
    async def create_session(
        self,
        user_id: int,
        session_type: str,
        status: str = "active",
        context_files: Optional[List[str]] = None,
        display_title: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Создать новую сессию"""
        import json
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                INSERT INTO sessions (user_id, session_type, status, context_files, display_title)
                VALUES (?, ?, ?, ?, ?)
            """, (user_id, session_type, status, json.dumps(context_files or []), display_title))
            await db.commit()
            
            session_id = cursor.lastrowid
            cursor = await db.execute("""
                SELECT id, user_id, session_type, status, context_files, cursor_chat_id, display_title, created_at, updated_at
                FROM sessions WHERE id = ?
            """, (session_id,))
            row = await cursor.fetchone()
            return {
                "id": row[0],
                "user_id": row[1],
                "session_type": row[2],
                "status": row[3],
                "context_files": json.loads(row[4]) if row[4] else [],
                "cursor_chat_id": row[5],
                "display_title": row[6],
                "created_at": row[7],
                "updated_at": row[8]
            }
    
    async def get_session(self, session_id: int) -> Optional[Dict[str, Any]]:
        """Получить сессию по ID"""
        import json
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                SELECT id, user_id, session_type, status, context_files, cursor_chat_id, display_title, created_at, updated_at
                FROM sessions WHERE id = ?
            """, (session_id,))
            row = await cursor.fetchone()
            if not row:
                return None
            
            return {
                "id": row[0],
                "user_id": row[1],
                "session_type": row[2],
                "status": row[3],
                "context_files": json.loads(row[4]) if row[4] else [],
                "cursor_chat_id": row[5],
                "display_title": row[6],
                "created_at": row[7],
                "updated_at": row[8]
            }
    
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
        import json
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                SELECT id, user_id, session_type, status, context_files, cursor_chat_id, display_title, created_at, updated_at
                FROM sessions 
                WHERE user_id = ? AND status = 'active'
                ORDER BY created_at DESC
                LIMIT 1
            """, (user_id,))
            row = await cursor.fetchone()
            if not row:
                return None
            
            return {
                "id": row[0],
                "user_id": row[1],
                "session_type": row[2],
                "status": row[3],
                "context_files": json.loads(row[4]) if row[4] else [],
                "cursor_chat_id": row[5],
                "display_title": row[6],
                "created_at": row[7],
                "updated_at": row[8]
            }
    
    async def get_user_sessions(
        self,
        user_id: int,
        limit: Optional[int] = None,
        status: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Получить список сессий пользователя"""
        import json
        async with aiosqlite.connect(self.db_path) as db:
            query = "SELECT id, user_id, session_type, status, context_files, cursor_chat_id, display_title, created_at, updated_at FROM sessions WHERE user_id = ?"
            params = [user_id]
            
            if status:
                query += " AND status = ?"
                params.append(status)
            
            query += " ORDER BY created_at DESC"
            
            if limit:
                query += f" LIMIT {limit}"
            
            cursor = await db.execute(query, tuple(params))
            rows = await cursor.fetchall()
            
            sessions = []
            for row in rows:
                sessions.append({
                    "id": row[0],
                    "user_id": row[1],
                    "session_type": row[2],
                    "status": row[3],
                    "context_files": json.loads(row[4]) if row[4] else [],
                    "cursor_chat_id": row[5],
                    "display_title": row[6],
                    "created_at": row[7],
                    "updated_at": row[8]
                })
            
            return sessions

    def _session_row_to_dict(self, row: tuple, *, message_count: Optional[int] = None) -> Dict[str, Any]:
        import json
        out = {
            "id": row[0],
            "user_id": row[1],
            "session_type": row[2],
            "status": row[3],
            "context_files": json.loads(row[4]) if row[4] else [],
            "cursor_chat_id": row[5],
            "display_title": row[6],
            "created_at": row[7],
            "updated_at": row[8],
        }
        if message_count is not None:
            out["message_count"] = int(message_count)
        return out

    async def count_user_sessions(
        self,
        user_id: int,
        *,
        status: Optional[str] = None,
        exclude_deleted: bool = True,
    ) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            clauses = ["user_id = ?"]
            params: List[Any] = [user_id]
            if status:
                clauses.append("status = ?")
                params.append(status)
            elif exclude_deleted:
                clauses.append("status NOT IN ('deleted', 'archived')")
            cursor = await db.execute(
                f"SELECT COUNT(*) FROM sessions WHERE {' AND '.join(clauses)}",
                tuple(params),
            )
            row = await cursor.fetchone()
            return int(row[0]) if row else 0

    async def get_user_sessions_with_counts(
        self,
        user_id: int,
        *,
        limit: Optional[int] = None,
        offset: int = 0,
        status: Optional[str] = None,
        exclude_deleted: bool = True,
    ) -> List[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            clauses = ["s.user_id = ?"]
            params: List[Any] = [user_id]
            if status:
                clauses.append("s.status = ?")
                params.append(status)
            elif exclude_deleted:
                clauses.append("s.status NOT IN ('deleted', 'archived')")
            query = f"""
                SELECT s.id, s.user_id, s.session_type, s.status, s.context_files,
                       s.cursor_chat_id, s.display_title, s.created_at, s.updated_at,
                       COALESCE(c.cnt, 0) AS message_count
                FROM sessions s
                LEFT JOIN (
                    SELECT session_id, COUNT(*) AS cnt
                    FROM messages
                    GROUP BY session_id
                ) c ON c.session_id = s.id
                WHERE {' AND '.join(clauses)}
                ORDER BY s.updated_at DESC, s.created_at DESC
            """
            if limit is not None:
                query += " LIMIT ?"
                params.append(int(limit))
                query += " OFFSET ?"
                params.append(max(0, int(offset)))
            elif offset:
                query += " OFFSET ?"
                params.append(max(0, int(offset)))
            cursor = await db.execute(query, tuple(params))
            rows = await cursor.fetchall()
            return [
                self._session_row_to_dict(row[:9], message_count=row[9])
                for row in rows
            ]

    async def count_session_messages(self, session_id: int) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ?",
                (session_id,),
            )
            row = await cursor.fetchone()
            return int(row[0]) if row else 0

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
        async with aiosqlite.connect(self.db_path) as db:
            try:
                search_id = int(needle.lstrip("#"))
            except ValueError:
                search_id = None
            if search_id is not None:
                cursor = await db.execute(
                    """
                    SELECT s.id, s.user_id, s.session_type, s.status, s.context_files,
                           s.cursor_chat_id, s.display_title, s.created_at, s.updated_at,
                           COALESCE(c.cnt, 0) AS message_count
                    FROM sessions s
                    LEFT JOIN (
                        SELECT session_id, COUNT(*) AS cnt
                        FROM messages
                        GROUP BY session_id
                    ) c ON c.session_id = s.id
                    WHERE s.user_id = ? AND s.id = ? AND s.status NOT IN ('deleted', 'archived')
                    """,
                    (user_id, search_id),
                )
                row = await cursor.fetchone()
                return [self._session_row_to_dict(row[:9], message_count=row[9])] if row else []

            like = f"%{needle.lower()}%"
            cursor = await db.execute(
                """
                SELECT s.id, s.user_id, s.session_type, s.status, s.context_files,
                       s.cursor_chat_id, s.display_title, s.created_at, s.updated_at,
                       COALESCE(c.cnt, 0) AS message_count
                FROM sessions s
                LEFT JOIN (
                    SELECT session_id, COUNT(*) AS cnt
                    FROM messages
                    GROUP BY session_id
                ) c ON c.session_id = s.id
                WHERE s.user_id = ?
                  AND s.status NOT IN ('deleted', 'archived')
                  AND (
                    LOWER(COALESCE(s.display_title, '')) LIKE ?
                    OR EXISTS (
                        SELECT 1 FROM messages m
                        WHERE m.session_id = s.id AND LOWER(m.content) LIKE ?
                    )
                  )
                ORDER BY s.updated_at DESC, s.created_at DESC
                LIMIT ?
                """,
                (user_id, like, like, int(limit)),
            )
            rows = await cursor.fetchall()
            return [
                self._session_row_to_dict(row[:9], message_count=row[9])
                for row in rows
            ]
    
    async def update_session(
        self,
        session_id: int,
        status: Optional[str] = None,
        context_files: Optional[List[str]] = None,
        cursor_chat_id: Optional[str] = None,
        display_title: Optional[str] = None,
    ) -> None:
        """Обновить сессию"""
        import json
        updates = []
        params = []
        
        if status:
            updates.append("status = ?")
            params.append(status)
        
        if context_files is not None:
            updates.append("context_files = ?")
            params.append(json.dumps(context_files))
        
        if cursor_chat_id is not None:
            updates.append("cursor_chat_id = ?")
            # Пустая строка означает сброс cursor_chat_id
            params.append(cursor_chat_id if cursor_chat_id else None)
        
        if display_title is not None:
            updates.append("display_title = ?")
            params.append(display_title)
        
        updates.append("updated_at = CURRENT_TIMESTAMP")
        params.append(session_id)
        
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(f"""
                UPDATE sessions 
                SET {', '.join(updates)}
                WHERE id = ?
            """, params)
            await db.commit()
    
    async def add_message(
        self,
        session_id: int,
        role: str,
        content: str,
        client_message_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Добавить сообщение в сессию"""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                INSERT INTO messages (session_id, role, content, client_message_id)
                VALUES (?, ?, ?, ?)
            """, (session_id, role, content, client_message_id))
            message_id = cursor.lastrowid
            await db.execute(
                "UPDATE sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (session_id,),
            )
            await db.commit()
            cursor = await db.execute("""
                SELECT id, session_id, role, content, created_at, structured_ui, client_message_id
                FROM messages WHERE id = ?
            """, (message_id,))
            row = await cursor.fetchone()
            return self._message_row_to_dict(row)

    async def get_message_by_client_id(
        self,
        session_id: int,
        client_message_id: str,
    ) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT id, session_id, role, content, created_at, structured_ui, client_message_id
                FROM messages
                WHERE session_id = ? AND client_message_id = ?
                LIMIT 1
                """,
                (session_id, client_message_id),
            )
            row = await cursor.fetchone()
            return self._message_row_to_dict(row) if row else None
    
    async def set_message_structured_ui(
        self,
        message_id: int,
        structured_ui: Dict[str, Any],
    ) -> None:
        payload = json.dumps(structured_ui, ensure_ascii=False, separators=(",", ":"))
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE messages SET structured_ui = ? WHERE id = ?",
                (payload, message_id),
            )
            await db.commit()
    
    async def get_session_messages(
        self,
        session_id: int,
        limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Получить историю сообщений сессии"""
        async with aiosqlite.connect(self.db_path) as db:
            query = "SELECT * FROM messages WHERE session_id = ? ORDER BY created_at ASC"
            if limit:
                query += f" LIMIT {limit}"
            
            cursor = await db.execute(query, (session_id,))
            rows = await cursor.fetchall()
            return [self._message_row_to_dict(row) for row in rows]

    def _message_row_to_dict(self, row: tuple) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "id": row[0],
            "session_id": row[1],
            "role": row[2],
            "content": row[3],
            "created_at": row[4],
        }
        if len(row) > 5 and row[5]:
            try:
                payload["structured_ui"] = json.loads(row[5])
            except (TypeError, json.JSONDecodeError):
                payload["structured_ui"] = row[5]
        if len(row) > 6 and row[6]:
            payload["client_message_id"] = row[6]
        # After ALTER: metadata_json is typically column index 7 on SELECT *.
        if len(row) > 7 and row[7]:
            try:
                payload["metadata"] = json.loads(row[7])
            except (TypeError, json.JSONDecodeError):
                payload["metadata"] = None
        return payload

    async def get_session_messages_window(
        self,
        session_id: int,
        *,
        limit: int,
        before_id: Optional[int] = None,
    ) -> tuple[List[Dict[str, Any]], int, bool]:
        """Последние N сообщений или N сообщений старше before_id (порядок ASC)."""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ?",
                (session_id,),
            )
            total = int((await cursor.fetchone())[0])

            if before_id is not None:
                cursor = await db.execute(
                    """
                    SELECT * FROM messages
                    WHERE session_id = ? AND id < ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (session_id, before_id, limit),
                )
            else:
                cursor = await db.execute(
                    """
                    SELECT * FROM messages
                    WHERE session_id = ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (session_id, limit),
                )
            rows = list(reversed(await cursor.fetchall()))
            messages = [self._message_row_to_dict(row) for row in rows]

            has_more = False
            if messages:
                oldest_id = messages[0]["id"]
                cursor = await db.execute(
                    "SELECT COUNT(*) FROM messages WHERE session_id = ? AND id < ?",
                    (session_id, oldest_id),
                )
                has_more = int((await cursor.fetchone())[0]) > 0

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
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                INSERT INTO attachments 
                (session_id, message_id, file_type, file_id, file_path, file_name, file_size)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (session_id, message_id, file_type, file_id, file_path, file_name, file_size))
            await db.commit()
            
            attachment_id = cursor.lastrowid
            cursor = await db.execute("""
                SELECT id, session_id, message_id, file_type, file_id, file_path, 
                       file_name, file_size, created_at
                FROM attachments WHERE id = ?
            """, (attachment_id,))
            row = await cursor.fetchone()
            return {
                "id": row[0],
                "session_id": row[1],
                "message_id": row[2],
                "file_type": row[3],
                "file_id": row[4],
                "file_path": row[5],
                "file_name": row[6],
                "file_size": row[7],
                "created_at": row[8]
            }
    
    async def get_session_attachments(self, session_id: int) -> List[Dict[str, Any]]:
        """Получить вложения сессии"""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                SELECT * FROM attachments WHERE session_id = ? ORDER BY created_at ASC
            """, (session_id,))
            rows = await cursor.fetchall()
            return [
                {
                    "id": row[0],
                    "session_id": row[1],
                    "message_id": row[2],
                    "file_type": row[3],
                    "file_id": row[4],
                    "file_path": row[5],
                    "file_name": row[6],
                    "file_size": row[7],
                    "created_at": row[8]
                }
                for row in rows
            ]
    
    async def add_transcription(
        self,
        attachment_id: int,
        text: str,
        language: Optional[str] = None
    ) -> Dict[str, Any]:
        """Добавить транскрипцию"""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                INSERT INTO transcriptions (attachment_id, text, language)
                VALUES (?, ?, ?)
            """, (attachment_id, text, language))
            await db.commit()
            
            transcription_id = cursor.lastrowid
            cursor = await db.execute("""
                SELECT id, attachment_id, text, language, created_at
                FROM transcriptions WHERE id = ?
            """, (transcription_id,))
            row = await cursor.fetchone()
            return {
                "id": row[0],
                "attachment_id": row[1],
                "text": row[2],
                "language": row[3],
                "created_at": row[4]
            }
    
    async def get_last_voice_attachment(
        self,
        user_id: int
    ) -> Optional[Dict[str, Any]]:
        """Получить последнее голосовое сообщение пользователя"""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                SELECT a.id, a.session_id, a.message_id, a.file_type, a.file_id, 
                       a.file_path, a.file_name, a.file_size, a.created_at
                FROM attachments a
                JOIN sessions s ON a.session_id = s.id
                WHERE s.user_id = ? AND a.file_type = 'voice'
                ORDER BY a.created_at DESC
                LIMIT 1
            """, (user_id,))
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "session_id": row[1],
                "message_id": row[2],
                "file_type": row[3],
                "file_id": row[4],
                "file_path": row[5],
                "file_name": row[6],
                "file_size": row[7],
                "created_at": row[8]
            }
    
    async def get_transcription(
        self,
        attachment_id: int
    ) -> Optional[Dict[str, Any]]:
        """Получить транскрипцию по ID вложения"""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                SELECT id, attachment_id, text, language, created_at
                FROM transcriptions WHERE attachment_id = ?
                ORDER BY created_at DESC
                LIMIT 1
            """, (attachment_id,))
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "attachment_id": row[1],
                "text": row[2],
                "language": row[3],
                "created_at": row[4]
            }
    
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
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                INSERT INTO file_changes 
                (session_id, file_path, change_type, old_content, new_content, file_hash)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (session_id, file_path, change_type, old_content, new_content, file_hash))
            await db.commit()
            
            change_id = cursor.lastrowid
            cursor = await db.execute("""
                SELECT id, session_id, file_path, change_type, old_content, 
                       new_content, file_hash, created_at
                FROM file_changes WHERE id = ?
            """, (change_id,))
            row = await cursor.fetchone()
            return {
                "id": row[0],
                "session_id": row[1],
                "file_path": row[2],
                "change_type": row[3],
                "old_content": row[4],
                "new_content": row[5],
                "file_hash": row[6],
                "created_at": row[7]
            }
    
    async def get_file_changes(
        self,
        session_id: Optional[int] = None,
        file_path: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Получить историю изменений файлов"""
        conditions = []
        params = []
        
        if session_id:
            conditions.append("session_id = ?")
            params.append(session_id)
        
        if file_path:
            conditions.append("file_path = ?")
            params.append(file_path)
        
        where_clause = " AND ".join(conditions) if conditions else "1=1"
        
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(f"""
                SELECT * FROM file_changes 
                WHERE {where_clause}
                ORDER BY created_at DESC
            """, params)
            rows = await cursor.fetchall()
            return [
                {
                    "id": row[0],
                    "session_id": row[1],
                    "file_path": row[2],
                    "change_type": row[3],
                    "old_content": row[4],
                    "new_content": row[5],
                    "file_hash": row[6],
                    "created_at": row[7]
                }
                for row in rows
            ]
    
    async def get_file_change(self, change_id: int) -> Optional[Dict[str, Any]]:
        """Получить конкретное изменение"""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                SELECT * FROM file_changes WHERE id = ?
            """, (change_id,))
            row = await cursor.fetchone()
            if not row:
                return None
            
            return {
                "id": row[0],
                "session_id": row[1],
                "file_path": row[2],
                "change_type": row[3],
                "old_content": row[4],
                "new_content": row[5],
                "file_hash": row[6],
                "created_at": row[7]
            }
    
    async def is_user_allowed(self, telegram_id: int) -> bool:
        """Проверить, разрешен ли доступ пользователю"""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                SELECT is_allowed FROM users WHERE telegram_id = ?
            """, (telegram_id,))
            row = await cursor.fetchone()
            return bool(row[0]) if row else False
    
    async def is_user_admin(self, telegram_id: int) -> bool:
        """Проверить, является ли пользователь администратором"""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                SELECT is_admin, role FROM users WHERE telegram_id = ?
            """, (telegram_id,))
            row = await cursor.fetchone()
            if not row:
                return False
            return bool(row[0]) or (row[1] == "admin")
    
    async def allow_user(self, telegram_id: int) -> None:
        """Разрешить доступ пользователю"""
        async with aiosqlite.connect(self.db_path) as db:
            # Создать пользователя, если его нет
            await db.execute("""
                INSERT OR IGNORE INTO users (telegram_id, is_allowed)
                VALUES (?, 1)
            """, (telegram_id,))
            await db.execute("""
                UPDATE users SET is_allowed = 1 WHERE telegram_id = ?
            """, (telegram_id,))
            await db.commit()
    
    async def disallow_user(self, telegram_id: int) -> None:
        """Запретить доступ пользователю"""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("""
                UPDATE users SET is_allowed = 0 WHERE telegram_id = ?
            """, (telegram_id,))
            await db.commit()
    
    async def set_user_admin(self, telegram_id: int, is_admin: bool) -> None:
        """Установить права администратора пользователю"""
        async with aiosqlite.connect(self.db_path) as db:
            # Создать пользователя, если его нет, и установить права
            await db.execute("""
                INSERT OR IGNORE INTO users (telegram_id, is_admin, is_allowed)
                VALUES (?, ?, 1)
            """, (telegram_id, 1 if is_admin else 0))
            await db.execute("""
                UPDATE users SET is_admin = ?, is_allowed = 1 WHERE telegram_id = ?
            """, (1 if is_admin else 0, telegram_id))
            await db.commit()
    
    async def get_allowed_users(self) -> List[Dict[str, Any]]:
        """Получить список всех разрешенных пользователей"""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("""
                SELECT id, telegram_id, username, is_allowed, is_admin, created_at
                FROM users
                WHERE is_allowed = 1
                ORDER BY created_at DESC
            """)
            rows = await cursor.fetchall()
            return [
                {
                    "id": row[0],
                    "telegram_id": row[1],
                    "username": row[2],
                    "is_allowed": bool(row[3]),
                    "is_admin": bool(row[4]),
                    "created_at": row[5]
                }
                for row in rows
            ]

    async def upsert_user_device(
        self,
        user_id: int,
        device_token: str,
        platform: str,
        apns_environment: str,
        app_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO user_devices
                    (user_id, device_token, platform, apns_environment, app_version, updated_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id, device_token) DO UPDATE SET
                    platform = excluded.platform,
                    apns_environment = excluded.apns_environment,
                    app_version = excluded.app_version,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (user_id, device_token, platform, apns_environment, app_version),
            )
            await db.commit()
            cursor = await db.execute(
                """
                SELECT id, user_id, device_token, platform, apns_environment, app_version, updated_at
                FROM user_devices
                WHERE user_id = ? AND device_token = ?
                """,
                (user_id, device_token),
            )
            row = await cursor.fetchone()
            return {
                "id": row[0],
                "user_id": row[1],
                "device_token": row[2],
                "platform": row[3],
                "apns_environment": row[4],
                "app_version": row[5],
                "updated_at": row[6],
            }

    async def delete_user_device(self, user_id: int, device_token: str) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "DELETE FROM user_devices WHERE user_id = ? AND device_token = ?",
                (user_id, device_token),
            )
            await db.commit()

    async def list_user_devices(self, user_id: int) -> List[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT id, user_id, device_token, platform, apns_environment, app_version, updated_at
                FROM user_devices
                WHERE user_id = ?
                ORDER BY updated_at DESC
                """,
                (user_id,),
            )
            rows = await cursor.fetchall()
            return [
                {
                    "id": row[0],
                    "user_id": row[1],
                    "device_token": row[2],
                    "platform": row[3],
                    "apns_environment": row[4],
                    "app_version": row[5],
                    "updated_at": row[6],
                }
                for row in rows
            ]

    async def get_user_health_data_relative(self, user_id: int) -> str:
        from kb_app_api.health_paths import DEFAULT_HEALTH_DATA_RELATIVE

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT health_data_relative FROM users WHERE id = ?",
                (user_id,),
            )
            row = await cursor.fetchone()
            if not row or not row[0]:
                return DEFAULT_HEALTH_DATA_RELATIVE
            return str(row[0])

    async def set_user_health_data_relative(self, user_id: int, health_data_relative: str) -> str:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE users SET health_data_relative = ? WHERE id = ?",
                (health_data_relative, user_id),
            )
            await db.commit()
        return health_data_relative

    async def get_user_stt_provider(self, user_id: int) -> str:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT stt_provider FROM users WHERE id = ?",
                (user_id,),
            )
            row = await cursor.fetchone()
        if not row or not row[0]:
            return "auto"
        return str(row[0])

    async def set_user_stt_provider(self, user_id: int, stt_provider: str) -> str:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE users SET stt_provider = ? WHERE id = ?",
                (stt_provider, user_id),
            )
            await db.commit()
        return stt_provider

    async def create_session_share(
        self,
        session_id: int,
        token_hash: str,
        expires_at: Optional[str],
    ) -> Dict[str, Any]:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                UPDATE session_shares
                SET revoked_at = CURRENT_TIMESTAMP
                WHERE session_id = ? AND revoked_at IS NULL
                """,
                (session_id,),
            )
            cursor = await db.execute(
                """
                INSERT INTO session_shares (session_id, token_hash, expires_at)
                VALUES (?, ?, ?)
                """,
                (session_id, token_hash, expires_at),
            )
            await db.commit()
            share_id = cursor.lastrowid
            row = await (
                await db.execute(
                    """
                    SELECT id, session_id, token_hash, created_at, expires_at, revoked_at
                    FROM session_shares WHERE id = ?
                    """,
                    (share_id,),
                )
            ).fetchone()
            return {
                "id": row[0],
                "session_id": row[1],
                "token_hash": row[2],
                "created_at": row[3],
                "expires_at": row[4],
                "revoked_at": row[5],
            }

    async def revoke_session_shares(self, session_id: int) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                UPDATE session_shares
                SET revoked_at = CURRENT_TIMESTAMP
                WHERE session_id = ? AND revoked_at IS NULL
                """,
                (session_id,),
            )
            await db.commit()
            return int(cursor.rowcount or 0)

    async def get_active_share_by_token_hash(self, token_hash: str) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                SELECT id, session_id, token_hash, created_at, expires_at, revoked_at
                FROM session_shares
                WHERE token_hash = ?
                  AND revoked_at IS NULL
                  AND (expires_at IS NULL OR datetime(expires_at) > datetime('now'))
                """,
                (token_hash,),
            )
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "session_id": row[1],
                "token_hash": row[2],
                "created_at": row[3],
                "expires_at": row[4],
                "revoked_at": row[5],
            }

