"""Yandex OAuth and folder calls with a mocked Disk API. No real tokens."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    TestClient = None  # type: ignore

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_db_file: str | None = None
_kb_dir: str | None = None
_SECRET = "oauth-test-client-secret"
_TOKEN = "oauth-test-access-token"
_REFRESH = "oauth-test-refresh-token"
_REDIRECT = "https://kbapp.staging.coredan.ru/api/storage/bindings/yandex/oauth/callback"


def setUpModule() -> None:
    global _db_file, _kb_dir
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    _db_file = path
    _kb_dir = tempfile.mkdtemp()
    os.environ["DB_TYPE"] = "sqlite"
    os.environ["DB_FILE"] = _db_file
    os.environ["KB_APP_JWT_SECRET"] = "yandex-oauth-unit-jwt-secret"
    os.environ["KB_APP_OPEN_SIGNUP"] = "true"
    os.environ["KB_APP_NC_PROVISION_ENABLED"] = "false"
    os.environ["ACCESS_MODE"] = "open"
    os.environ["LOCAL_KB_PATH"] = _kb_dir
    os.environ["NEXTCLOUD_URL"] = "https://nc.example"
    from config import config

    config.DB_TYPE = "sqlite"
    config.DB_FILE = _db_file
    config.KB_APP_JWT_SECRET = "yandex-oauth-unit-jwt-secret"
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


def _response(status: int, payload: dict) -> httpx.Response:
    return httpx.Response(status, json=payload)


@unittest.skipUnless(TestClient is not None, "fastapi required")
class TestYandexOAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import asyncio

        from kb_app_api import auth_service
        from kb_app_api.main import app
        from kb_app_api.tests.auth_test_helpers import bearer_headers
        from utils.db_helpers import get_db

        cls.client = TestClient(app)

        async def _admin() -> None:
            db = await get_db()
            await auth_service.register_user(
                db,
                login="ydoauthadmin",
                password="password123",
                role="admin",
                is_admin=True,
                signup_source="test",
                provision_nc=False,
            )

        asyncio.run(_admin())
        admin = bearer_headers(cls.client, login="ydoauthadmin", password="password123")
        saved = cls.client.put(
            "/api/admin/storage/providers/yandex_disk",
            headers=admin,
            json={
                "enabled": True,
                "client_id": "clientid1",
                "client_secret": _SECRET,
                "redirect_uri": _REDIRECT,
            },
        )
        assert saved.status_code == 200, saved.text
        cls.user = bearer_headers(cls.client, login="ydoauthuser", password="password123")

    def setUp(self) -> None:
        from kb_app_api.storage import yandex_http

        self._http = yandex_http
        self._original = yandex_http.request
        self.calls: list[tuple[str, str]] = []

        async def _fake(method: str, url: str, **kwargs: object) -> httpx.Response:
            self.calls.append((method, url))
            if url.endswith("/token"):
                data = kwargs.get("data") or {}
                if isinstance(data, dict) and data.get("grant_type") == "refresh_token":
                    return _response(400, {"error": "invalid_grant"})
                return _response(
                    200,
                    {"access_token": _TOKEN, "refresh_token": _REFRESH, "expires_in": 3600},
                )
            if url.endswith("/resources") and method == "GET":
                return _response(
                    200,
                    {
                        "_embedded": {
                            "items": [
                                {"name": "Notes", "path": "disk:/Notes", "type": "dir"},
                                {"name": "note.md", "path": "disk:/Notes/note.md", "type": "file", "size": 4},
                            ]
                        }
                    },
                )
            if url.endswith("/resources/download"):
                return _response(200, {"href": "https://down.example/note.md"})
            if url == "https://down.example/note.md":
                return httpx.Response(200, content=b"note")
            return _response(500, {"error": "unexpected"})

        yandex_http.request = _fake  # type: ignore[assignment]

    def tearDown(self) -> None:
        self._http.request = self._original

    def test_callback_stores_tokens_encrypted_and_lists_folders(self) -> None:
        started = self.client.post(
            "/api/storage/bindings/yandex/oauth/start",
            headers=self.user,
        )
        self.assertEqual(started.status_code, 200, started.text)
        self.assertNotIn(_SECRET, started.text)
        state = started.json()["state"]
        done = self.client.post(
            "/api/storage/bindings/yandex/oauth/callback",
            headers=self.user,
            json={"code": "auth-code", "state": state},
        )
        self.assertEqual(done.status_code, 200, done.text)
        self.assertNotIn(_TOKEN, done.text)
        self.assertNotIn(_REFRESH, done.text)
        self.assertNotIn(_SECRET, done.text)
        binding = done.json()["binding"]
        self.assertEqual(binding["provider"], "yandex_disk")
        self.assertEqual(binding["status"], "active")
        self.assertTrue(binding["has_credentials"])
        self.assertNotIn("credentials_enc", done.text)

        folders = self.client.get(
            f"/api/storage/bindings/{binding['id']}/folders?path=/",
            headers=self.user,
        )
        self.assertEqual(folders.status_code, 200, folders.text)
        self.assertEqual(folders.json()["folders"], [{"name": "Notes", "path": "/Notes"}])
        self.assertNotIn(_TOKEN, folders.text)

        whole = self.client.patch(
            f"/api/storage/bindings/{binding['id']}",
            headers=self.user,
            json={"remote_root": "/"},
        )
        self.assertEqual(whole.status_code, 200, whole.text)
        self.assertEqual(whole.json()["binding"]["remote_root"], "/")
        chosen = self.client.patch(
            f"/api/storage/bindings/{binding['id']}",
            headers=self.user,
            json={"remote_root": "/Notes"},
        )
        self.assertEqual(chosen.status_code, 200, chosen.text)
        self.assertEqual(chosen.json()["binding"]["remote_root"], "/Notes")
        self.assertTrue(chosen.json()["binding"]["meta"]["folder_chosen"])

        folder = Path(_kb_dir) / "users" / "ydoauthuser" / "workspaces" / "yandex-disk"
        folder.mkdir(parents=True, exist_ok=True)
        stale = folder / "gone.txt"
        stale.write_bytes(b"old")
        os.utime(stale, (1, 1))
        fresh = folder / "just-now.md"
        fresh.write_bytes(b"new")

        synced = self.client.post(
            f"/api/storage/bindings/{binding['id']}/sync",
            headers=self.user,
        )
        self.assertEqual(synced.status_code, 200, synced.text)
        self.assertEqual(synced.json()["downloaded"], 1)
        self.assertEqual(synced.json()["deleted"], 1)
        saved = folder / "note.md"
        self.assertEqual(saved.read_bytes(), b"note")
        self.assertFalse(stale.exists())
        self.assertEqual(fresh.read_bytes(), b"new")

    def test_browser_callback_redirects_without_echoing_the_code(self) -> None:
        started = self.client.post(
            "/api/storage/bindings/yandex/oauth/start",
            headers=self.user,
        )
        state = started.json()["state"]
        response = self.client.get(
            "/api/storage/bindings/yandex/oauth/callback",
            params={"code": "auth-code", "state": state},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, response.text)
        self.assertEqual(response.headers["location"], "/app/?yandex=connected")
        self.assertNotIn("auth-code", response.headers["location"])

    def test_deleted_local_file_is_removed_on_the_disk(self) -> None:
        import asyncio

        from kb_app_api.storage import yandex_disk

        deleted: list[str] = []

        async def fake_delete(_binding: dict, remote: str) -> None:
            deleted.append(remote)

        original = yandex_disk.delete_path
        yandex_disk.delete_path = fake_delete
        try:
            asyncio.run(
                yandex_disk.push_changes(
                    {"meta": {"folder_chosen": True}, "remote_root": "/"},
                    Path("/tmp"),
                    [{"path": "sync-probe.md", "type": "deleted"}],
                )
            )
        finally:
            yandex_disk.delete_path = original
        self.assertEqual(deleted, ["/sync-probe.md"])
