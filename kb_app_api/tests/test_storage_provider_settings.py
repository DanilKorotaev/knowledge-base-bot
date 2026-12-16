"""Yandex Disk stays off until an admin stores an encrypted OAuth client."""
from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    TestClient = None  # type: ignore

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_db_file: str | None = None
_kb_dir: str | None = None

_SECRET = "staging-client-secret-value"
_REDIRECT = "https://kbapp.staging.coredan.ru/api/storage/bindings/yandex/oauth/callback"


def setUpModule() -> None:
    global _db_file, _kb_dir
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    _db_file = path
    _kb_dir = tempfile.mkdtemp()
    os.environ["DB_TYPE"] = "sqlite"
    os.environ["DB_FILE"] = _db_file
    os.environ["KB_APP_JWT_SECRET"] = "yandex-settings-jwt"
    os.environ["KB_APP_OPEN_SIGNUP"] = "true"
    os.environ["KB_APP_NC_PROVISION_ENABLED"] = "false"
    os.environ["ACCESS_MODE"] = "open"
    os.environ["LOCAL_KB_PATH"] = _kb_dir
    os.environ["NEXTCLOUD_URL"] = "https://nc.example"
    from config import config

    config.DB_TYPE = "sqlite"
    config.DB_FILE = _db_file
    config.KB_APP_JWT_SECRET = "yandex-settings-jwt"
    config.KB_APP_OPEN_SIGNUP = True
    config.KB_APP_NC_PROVISION_ENABLED = False
    config.ACCESS_MODE = "open"
    config.LOCAL_KB_PATH = _kb_dir
    config.NEXTCLOUD_URL = "https://nc.example"
    import utils.db_helpers as db_helpers

    db_helpers._db_instance = None


def tearDownModule() -> None:
    if _db_file and os.path.isfile(_db_file):
        try:
            os.unlink(_db_file)
        except OSError:
            pass


@unittest.skipUnless(TestClient is not None, "fastapi required")
class TestYandexDiskProviderSettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import asyncio

        from kb_app_api import auth_service
        from kb_app_api.main import app
        from kb_app_api.tests.auth_test_helpers import bearer_headers
        from utils.db_helpers import get_db

        cls.client = TestClient(app)

        async def _users() -> None:
            db = await get_db()
            await auth_service.register_user(
                db,
                login="ydadmin",
                password="password123",
                role="admin",
                is_admin=True,
                signup_source="test",
                provision_nc=False,
            )

        asyncio.run(_users())
        cls.admin = bearer_headers(cls.client, login="ydadmin", password="password123")
        cls.user = bearer_headers(cls.client, login="yduser", password="password123")

    def test_clean_instance_keeps_yandex_off(self) -> None:
        providers = self.client.get("/api/storage/providers", headers=self.user)
        self.assertEqual(providers.status_code, 200, providers.text)
        self.assertEqual(providers.json()["yandex_disk"], {"enabled": False})

        start = self.client.post(
            "/api/storage/bindings/yandex/oauth/start",
            headers=self.user,
        )
        self.assertEqual(start.status_code, 503, start.text)
        self.assertEqual(start.json()["error"]["code"], "yandex_disk_disabled")
        self.assertNotIn(_SECRET, start.text)

        admin_view = self.client.get(
            "/api/admin/storage/providers/yandex_disk",
            headers=self.admin,
        )
        self.assertEqual(admin_view.status_code, 200, admin_view.text)
        self.assertFalse(admin_view.json()["enabled"])
        self.assertFalse(admin_view.json()["client_secret_set"])

        forbidden = self.client.get(
            "/api/admin/storage/providers/yandex_disk",
            headers=self.user,
        )
        self.assertEqual(forbidden.status_code, 403, forbidden.text)

    def test_put_enables_provider_without_leaking_the_secret(self) -> None:
        log = logging.getLogger("kb_app_api.storage.provider_settings")
        log.setLevel(logging.INFO)
        with self.assertLogs("kb_app_api.storage.provider_settings", level="INFO") as captured:
            saved = self.client.put(
                "/api/admin/storage/providers/yandex_disk",
                headers=self.admin,
                json={
                    "enabled": True,
                    "client_id": "clientid1",
                    "client_secret": _SECRET,
                    "redirect_uri": _REDIRECT,
                },
            )
        self.assertEqual(saved.status_code, 200, saved.text)
        body = saved.json()
        self.assertTrue(body["enabled"])
        self.assertTrue(body["client_secret_set"])
        self.assertEqual(body["client_id"], "clientid1")
        self.assertNotIn(_SECRET, saved.text)
        self.assertNotIn("client_secret_enc", saved.text)
        self.assertNotIn(_SECRET, "\n".join(captured.output))

        providers = self.client.get("/api/storage/providers", headers=self.user)
        self.assertEqual(providers.json()["yandex_disk"], {"enabled": True})
        self.assertNotIn(_SECRET, providers.text)
        self.assertNotIn("clientid1", providers.text)

        again = self.client.put(
            "/api/admin/storage/providers/yandex_disk",
            headers=self.admin,
            json={
                "enabled": True,
                "client_id": "clientid1",
                "redirect_uri": _REDIRECT,
            },
        )
        self.assertEqual(again.status_code, 200, again.text)
        self.assertTrue(again.json()["client_secret_set"])
        self.assertIsNone(again.json()["max_files"])
        self.assertIsNone(again.json()["max_bytes"])
        self.assertNotIn(_SECRET, again.text)

        capped = self.client.put(
            "/api/admin/storage/providers/yandex_disk",
            headers=self.admin,
            json={
                "enabled": True,
                "client_id": "clientid1",
                "redirect_uri": _REDIRECT,
                "max_files": 30,
                "max_bytes": 8 * 1024 * 1024,
            },
        )
        self.assertEqual(capped.status_code, 200, capped.text)
        self.assertEqual(capped.json()["max_files"], 30)
        self.assertEqual(capped.json()["max_bytes"], 8 * 1024 * 1024)
        self.assertTrue(capped.json()["client_secret_set"])

        cleared = self.client.put(
            "/api/admin/storage/providers/yandex_disk",
            headers=self.admin,
            json={
                "enabled": True,
                "client_id": "clientid1",
                "redirect_uri": _REDIRECT,
                "max_files": 0,
                "max_bytes": None,
            },
        )
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertIsNone(cleared.json()["max_files"])
        self.assertIsNone(cleared.json()["max_bytes"])

        start = self.client.post(
            "/api/storage/bindings/yandex/oauth/start",
            headers=self.user,
        )
        self.assertEqual(start.status_code, 200, start.text)
        self.assertIn("https://oauth.yandex.ru/authorize?", start.json()["authorize_url"])
        self.assertNotIn(_SECRET, start.text)

    def test_cannot_enable_a_fresh_provider_without_a_secret(self) -> None:
        import asyncio

        async def _wipe() -> None:
            import aiosqlite

            from kb_app_api.storage.provider_settings import load_yandex_disk_settings
            from utils.db_helpers import get_db

            await load_yandex_disk_settings()
            db = await get_db()
            async with aiosqlite.connect(db.db_path) as conn:
                await conn.execute(
                    "DELETE FROM app_settings WHERE key = ?",
                    ("storage.yandex_disk",),
                )
                await conn.commit()

        asyncio.run(_wipe())
        rejected = self.client.put(
            "/api/admin/storage/providers/yandex_disk",
            headers=self.admin,
            json={
                "enabled": True,
                "client_id": "clientid2",
                "redirect_uri": _REDIRECT,
            },
        )
        self.assertEqual(rejected.status_code, 400, rejected.text)
        self.assertEqual(rejected.json()["error"]["code"], "validation_error")
        self.assertNotIn(_SECRET, rejected.text)

        providers = self.client.get("/api/storage/providers", headers=self.user)
        self.assertFalse(providers.json()["yandex_disk"]["enabled"])
