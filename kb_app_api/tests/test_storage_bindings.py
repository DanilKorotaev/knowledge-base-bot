"""Storage bindings: Nextcloud migration, adapter sync, no credential leak."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    TestClient = None  # type: ignore

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_db_file: str | None = None
_kb_dir: str | None = None


def setUpModule() -> None:
    global _db_file, _kb_dir
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    _db_file = path
    _kb_dir = tempfile.mkdtemp()
    os.environ["DB_TYPE"] = "sqlite"
    os.environ["DB_FILE"] = _db_file
    os.environ["KB_APP_JWT_SECRET"] = "storage-unit-jwt"
    os.environ["KB_APP_OPEN_SIGNUP"] = "true"
    os.environ["KB_APP_NC_PROVISION_ENABLED"] = "false"
    os.environ["ACCESS_MODE"] = "open"
    os.environ["LOCAL_KB_PATH"] = _kb_dir
    os.environ["NEXTCLOUD_URL"] = "https://nc.example"
    os.environ["ENABLE_SYNC"] = "true"
    from config import config

    config.DB_TYPE = "sqlite"
    config.DB_FILE = _db_file
    config.KB_APP_JWT_SECRET = "storage-unit-jwt"
    config.KB_APP_OPEN_SIGNUP = True
    config.KB_APP_NC_PROVISION_ENABLED = False
    config.ACCESS_MODE = "open"
    config.LOCAL_KB_PATH = _kb_dir
    config.NEXTCLOUD_URL = "https://nc.example"
    config.ENABLE_SYNC = True
    import utils.db_helpers as db_helpers

    db_helpers._db_instance = None


def tearDownModule() -> None:
    if _db_file and os.path.isfile(_db_file):
        try:
            os.unlink(_db_file)
        except OSError:
            pass


@unittest.skipUnless(TestClient is not None, "fastapi required")
class TestStorageBindings(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from kb_app_api.main import app

        cls.client = TestClient(app)

    def test_backfill_copies_legacy_nextcloud_columns(self) -> None:
        import aiosqlite
        from kb_app_api.nc_token_crypto import encrypt_nc_token

        enc = encrypt_nc_token("legacy-app-pw")

        async def _seed():
            from utils.db_helpers import get_db

            db = await get_db()
            async with aiosqlite.connect(db.db_path) as conn:
                await conn.execute(
                    """
                    INSERT INTO users (
                        telegram_id, username, login, password_hash, is_allowed,
                        nextcloud_username, kb_folder, nc_app_password_enc,
                        vault_root_relative
                    ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)
                    """,
                    (
                        -4242,
                        "legacy",
                        "legacy",
                        "hash",
                        "legacy",
                        "/Notes",
                        enc,
                        "users/legacy",
                    ),
                )
                await conn.commit()
                cursor = await conn.execute(
                    "SELECT id FROM users WHERE login = ?",
                    ("legacy",),
                )
                user_id = (await cursor.fetchone())[0]
            await db.backfill_nextcloud_bindings()
            rows = await db.list_storage_bindings(user_id)
            await db.backfill_nextcloud_bindings()
            again = await db.list_storage_bindings(user_id)
            return rows, again

        rows, again = asyncio.run(_seed())
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["provider"], "nextcloud")
        self.assertEqual(row["remote_root"], "/Notes")
        self.assertEqual(row["local_subdir"], "")
        self.assertEqual(row["status"], "active")
        self.assertEqual(row["credentials_enc"], enc)
        self.assertEqual(row["meta"], {"layout": "vault-root"})

        self.assertEqual(len(again), 1)
        self.assertEqual(again[0]["id"], row["id"])

    def test_register_lists_binding_without_secrets(self) -> None:
        from kb_app_api.nc_token_crypto import encrypt_nc_token

        secret = "plain-app-password"
        enc = encrypt_nc_token(secret)
        r = self.client.post(
            "/api/auth/register",
            json={"login": "carol", "password": "password123"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["access_token"]
        user_id = r.json()["user"]["id"]
        headers = {"Authorization": f"Bearer {token}"}

        async def _store() -> None:
            from utils.db_helpers import get_db

            db = await get_db()
            await db.set_user_nc_app_password_enc(user_id, enc)
            await db.set_user_kb_folder(user_id, "/KnowledgeBase")

        asyncio.run(_store())

        listed = self.client.get("/api/storage/bindings", headers=headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        body = listed.json()
        self.assertNotIn(secret, listed.text)
        self.assertNotIn(enc, listed.text)
        self.assertNotIn("credentials_enc", listed.text)
        binding = body["bindings"][0]
        self.assertEqual(binding["provider"], "nextcloud")
        self.assertEqual(binding["remote_root"], "/KnowledgeBase")
        self.assertEqual(binding["status"], "active")
        self.assertTrue(binding["has_credentials"])

        providers = self.client.get("/api/storage/providers", headers=headers)
        self.assertEqual(providers.status_code, 200)
        self.assertEqual(
            providers.json(),
            {"nextcloud": {"enabled": True}, "yandex_disk": {"enabled": False}},
        )

    def test_for_user_syncs_through_adapter_binding(self) -> None:
        from kb_app_api.nc_token_crypto import encrypt_nc_token
        from services.sync_service import SyncService

        enc = encrypt_nc_token("user-app-pw")
        user = {
            "id": 7,
            "login": "alice",
            "nextcloud_username": "alice",
            "nc_app_password_enc": encrypt_nc_token("stale-column"),
            "kb_folder": "/Stale",
            "vault_root_relative": "users/alice",
        }
        binding = {
            "id": 3,
            "user_id": 7,
            "provider": "nextcloud",
            "label": "Nextcloud",
            "remote_root": "/FromBinding",
            "local_subdir": "",
            "credentials_enc": enc,
            "status": "active",
            "meta": {"layout": "vault-root"},
        }
        sync = SyncService.for_user(user, binding=binding)
        self.assertTrue(sync.enabled)
        self.assertEqual(sync.adapter.provider, "nextcloud")
        self.assertIs(sync.nextcloud_service, sync.adapter.service)
        self.assertEqual(sync.nextcloud_service.username, "alice")
        self.assertEqual(sync.nextcloud_service.password, "user-app-pw")
        self.assertEqual(sync.nextcloud_service.base_path, "FromBinding")
        self.assertEqual(
            sync.local_kb_path,
            (Path(_kb_dir) / "users" / "alice").resolve(),
        )

    def test_adapter_delegates_list_and_upload(self) -> None:
        from kb_app_api.storage.adapter import NextcloudAdapter

        service = MagicMock()
        service.enabled = True
        service.list_files = MagicMock(return_value=_async([{"path": "a.md"}]))
        service.upload_file = MagicMock(return_value=_async(True))
        adapter = NextcloudAdapter(
            service=service,
            binding={"provider": "nextcloud", "status": "active"},
        )

        async def _run() -> None:
            listed = await adapter.list_dir("notes")
            uploaded = await adapter.upload(Path("/tmp/a.md"), "notes/a.md")
            self.assertEqual(listed, [{"path": "a.md"}])
            self.assertTrue(uploaded)

        asyncio.run(_run())
        service.list_files.assert_called_once_with("notes", recursive=False)
        service.upload_file.assert_called_once()

    def test_adapter_dispatches_yandex_disk(self) -> None:
        from kb_app_api.storage.adapter import YandexDiskAdapter, adapter_for_binding

        binding = {"provider": "yandex_disk", "status": "disabled", "credentials_enc": ""}
        adapter = adapter_for_binding({"id": 1, "login": "alice"}, binding)
        self.assertIsInstance(adapter, YandexDiskAdapter)
        self.assertFalse(adapter.enabled)


def _async(value):
    async def _inner(*_args, **_kwargs):
        return value

    return _inner()


if __name__ == "__main__":
    unittest.main()
