"""STT settings + capabilities API."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    TestClient = None  # type: ignore[misc, assignment]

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
    os.environ["KB_APP_JWT_SECRET"] = "test-stt-secret"
    os.environ["KB_APP_OPEN_SIGNUP"] = "true"
    os.environ["KB_APP_NC_PROVISION_ENABLED"] = "false"
    os.environ["ACCESS_MODE"] = "open"
    os.environ["LOCAL_KB_PATH"] = _kb_dir
    Path(_kb_dir).mkdir(parents=True, exist_ok=True)
    from config import config

    config.DB_TYPE = "sqlite"
    config.DB_FILE = _db_file
    config.KB_APP_JWT_SECRET = "test-stt-secret"
    config.KB_APP_OPEN_SIGNUP = True
    config.KB_APP_NC_PROVISION_ENABLED = False
    config.ACCESS_MODE = "open"
    config.LOCAL_KB_PATH = Path(_kb_dir)
    import utils.db_helpers as db_helpers

    db_helpers._db_instance = None


def tearDownModule() -> None:
    if _db_file and os.path.isfile(_db_file):
        os.unlink(_db_file)
    if _kb_dir and os.path.isdir(_kb_dir):
        for root, _dirs, files in os.walk(_kb_dir, topdown=False):
            for name in files:
                Path(root, name).unlink(missing_ok=True)
            Path(root).rmdir()


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestSttSettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from kb_app_api.main import app
        from kb_app_api.tests.auth_test_helpers import bearer_headers

        cls.client = TestClient(app)
        cls.headers = bearer_headers(cls.client, login="sttuser")

    def test_settings_include_default_stt(self) -> None:
        # Reset in case another test mutated preference on shared user.
        self.client.patch(
            "/api/me/settings",
            headers=self.headers,
            json={"stt_provider": "auto"},
        )
        response = self.client.get("/api/me/settings", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["stt_provider"], "auto")
        self.assertIn("health_data_relative", body)

    def test_patch_stt_provider(self) -> None:
        response = self.client.patch(
            "/api/me/settings",
            headers=self.headers,
            json={"stt_provider": "whisper"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["stt_provider"], "whisper")

        bad = self.client.patch(
            "/api/me/settings",
            headers=self.headers,
            json={"stt_provider": "nosuch"},
        )
        self.assertIn(bad.status_code, (400, 422))

    def test_capabilities_stt(self) -> None:
        with patch(
            "kb_app_api.routes.capabilities.stt_capabilities",
            return_value={
                "providers": [
                    {"id": "whisper", "available": True, "offline": False},
                    {
                        "id": "gigaam",
                        "available": False,
                        "offline": True,
                        "enabled": False,
                        "reason": "disabled",
                    },
                ],
                "default": "auto",
                "fallback_to_whisper": True,
            },
        ):
            response = self.client.get("/api/capabilities/stt", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["default"], "auto")
        self.assertEqual(len(body["providers"]), 2)


if __name__ == "__main__":
    unittest.main()
