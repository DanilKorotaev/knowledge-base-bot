"""Boards HTTP routes + catalog."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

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
    os.environ["KB_APP_JWT_SECRET"] = "test-jwt-secret"
    os.environ["KB_APP_OPEN_SIGNUP"] = "true"
    os.environ["KB_APP_NC_PROVISION_ENABLED"] = "false"
    os.environ["ACCESS_MODE"] = "open"
    os.environ["KB_APP_API_BYPASS_ACCESS_CHECK"] = "true"
    os.environ["LOCAL_KB_PATH"] = _kb_dir
    Path(_kb_dir).mkdir(parents=True, exist_ok=True)


def tearDownModule() -> None:
    if _db_file and os.path.isfile(_db_file):
        try:
            os.unlink(_db_file)
        except OSError:
            pass


async def _seed_examples(*, user_id: int = 1) -> None:
    from copy import deepcopy

    from kb_app_api.boards import repository as repo
    from kb_app_api.tests.fixtures.board_definitions import EXAMPLE_DEMO_JOBS, EXAMPLE_DEMO_KPI

    await repo.ensure_boards_schema()
    for base in (EXAMPLE_DEMO_KPI, EXAMPLE_DEMO_JOBS):
        row = deepcopy(base)
        row["user_id"] = int(user_id)
        await repo.upsert_board_row(row)


class BoardsCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        import config as config_mod
        import kb_app_api.boards.repository as repo
        from utils.db_helpers import close_db

        config_mod.config.DB_TYPE = "sqlite"
        config_mod.config.DB_FILE = _db_file
        config_mod.config.LOCAL_KB_PATH = Path(_kb_dir or ".")
        repo._SCHEMA_READY = False  # noqa: SLF001
        await close_db()
        await _seed_examples()

    async def test_list_sorted_enabled(self) -> None:
        from kb_app_api.boards_catalog import list_boards

        boards = await list_boards()
        self.assertGreaterEqual(len(boards), 2)
        ids = [b["id"] for b in boards]
        self.assertIn("demo-kpi", ids)
        demo_idx = ids.index("demo-kpi")
        jobs_idx = ids.index("demo-active-jobs")
        self.assertLess(demo_idx, jobs_idx)

    async def test_detail_has_metric_and_table(self) -> None:
        from kb_app_api.boards_catalog import get_board_detail

        detail = await get_board_detail("demo-kpi")
        assert detail is not None
        screen = detail["document"]["screen"]
        flat_types: list[str] = []

        def walk(node: dict) -> None:
            flat_types.append(node["type"])
            for child in node.get("children") or []:
                walk(child)

        walk(screen)
        self.assertIn("metric", flat_types)
        self.assertIn("table", flat_types)
        self.assertIsNone(await get_board_detail("missing"))

    async def test_empty_seed_has_no_builtin_domain_boards(self) -> None:
        from kb_app_api.boards.seed import DEFAULT_BOARDS

        self.assertEqual(DEFAULT_BOARDS, [])


@unittest.skipUnless(TestClient is not None, "Нужен fastapi (requirements.txt бота)")
class BoardsRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import asyncio

        import config as config_mod
        import kb_app_api.boards.repository as repo

        os.environ["ACCESS_MODE"] = "open"
        os.environ["KB_APP_API_BYPASS_ACCESS_CHECK"] = "true"
        config_mod.config.KB_APP_JWT_SECRET = "test-jwt-secret"
        config_mod.config.KB_APP_OPEN_SIGNUP = True
        config_mod.config.KB_APP_NC_PROVISION_ENABLED = False
        config_mod.config.KB_APP_API_TELEGRAM_ID = 9000000009000003
        config_mod.config.DB_TYPE = "sqlite"
        config_mod.config.ACCESS_MODE = "open"
        config_mod.config.KB_APP_API_BYPASS_ACCESS_CHECK = True
        if _db_file:
            config_mod.config.DB_FILE = _db_file
        if _kb_dir:
            config_mod.config.LOCAL_KB_PATH = Path(_kb_dir)
        repo._SCHEMA_READY = False  # noqa: SLF001

        asyncio.run(_seed_examples(user_id=1))

        from kb_app_api.main import app

        cls.client = TestClient(app)
        from kb_app_api.tests.auth_test_helpers import bearer_headers
        cls.headers = bearer_headers(cls.client, login="boardsuser")
        me = cls.client.get("/api/auth/me", headers=cls.headers)
        assert me.status_code == 200, me.text
        me_body = me.json()
        user = me_body.get("user") if isinstance(me_body.get("user"), dict) else me_body
        uid = int(user["id"])
        asyncio.run(_seed_examples(user_id=uid))

    def test_list_boards(self) -> None:
        response = self.client.get("/api/boards", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertGreaterEqual(payload["total"], 2)
        ids = [b["id"] for b in payload["boards"]]
        self.assertIn("demo-kpi", ids)
        self.assertNotIn("car-fuel", ids)

    def test_put_and_delete_board(self) -> None:
        body = {
            "title": "Temp board",
            "subtitle": "api test",
            "kind": "cached_view",
            "sort_order": 50,
            "enabled": True,
            "definition": {"provider": "static"},
            "list_cell": {
                "kind": "metrics",
                "title": "Temp board",
                "subtitle": "api test",
                "metrics": [{"label": "X", "value": "1"}],
            },
            "rendered_document": {
                "schema_version": 1,
                "screen": {
                    "type": "vstack",
                    "id": "root",
                    "children": [{"type": "text", "id": "t", "text": "hi"}],
                },
            },
        }
        put = self.client.put("/api/boards/temp-board", headers=self.headers, json=body)
        self.assertEqual(put.status_code, 200, put.text)
        self.assertEqual(put.json()["board"]["id"], "temp-board")
        deleted = self.client.delete("/api/boards/temp-board", headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        missing = self.client.get("/api/boards/temp-board", headers=self.headers)
        self.assertEqual(missing.status_code, 404)

    def test_get_board_detail(self) -> None:
        response = self.client.get("/api/boards/demo-kpi", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["board"]["id"], "demo-kpi")
        self.assertEqual(payload["document"]["schema_version"], 1)

    def test_get_board_missing(self) -> None:
        response = self.client.get("/api/boards/nope", headers=self.headers)
        self.assertEqual(response.status_code, 404)

    def test_refresh_board(self) -> None:
        response = self.client.post("/api/boards/demo-active-jobs/refresh", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["board"]["kind"], "system")

    def test_unauthorized(self) -> None:
        response = self.client.get("/api/boards")
        self.assertIn(response.status_code, (401, 403))

    def test_boards_agent_token_bound_to_default_user(self) -> None:
        import config as config_mod

        agent = "test-boards-agent-token-32chars-min!!"
        config_mod.config.KB_BOARDS_AGENT_TOKEN = agent
        config_mod.config.KB_BOARDS_AGENT_DEFAULT_USER = "boardsuser"
        headers = {"Authorization": f"Bearer {agent}"}
        response = self.client.get("/api/boards", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertGreaterEqual(response.json()["total"], 1)

        # Same login in header is ok; another login is forbidden.
        ok_hdr = {
            "Authorization": f"Bearer {agent}",
            "X-KB-Boards-For-User": "boardsuser",
        }
        self.assertEqual(
            self.client.get("/api/boards", headers=ok_hdr).status_code, 200
        )
        other = {
            "Authorization": f"Bearer {agent}",
            "X-KB-Boards-For-User": "someoneelse",
        }
        self.assertEqual(
            self.client.get("/api/boards", headers=other).status_code, 403
        )

        # Agent token must not open non-boards routes.
        me = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {agent}"})
        self.assertIn(me.status_code, (401, 403))

        config_mod.config.KB_BOARDS_AGENT_DEFAULT_USER = None
        self.assertEqual(
            self.client.get("/api/boards", headers=headers).status_code, 401
        )

    def test_archive_and_restore_board(self) -> None:
        body = {
            "title": "Archive me",
            "kind": "cached_view",
            "enabled": True,
            "definition": {"provider": "static"},
            "list_cell": {"kind": "metrics", "title": "Archive me", "metrics": []},
            "rendered_document": {
                "schema_version": 1,
                "screen": {
                    "type": "vstack",
                    "id": "root",
                    "children": [{"type": "text", "id": "t", "text": "hi"}],
                },
            },
        }
        put = self.client.put("/api/boards/archive-me", headers=self.headers, json=body)
        self.assertEqual(put.status_code, 200, put.text)

        archived = self.client.post("/api/boards/archive-me/archive", headers=self.headers)
        self.assertEqual(archived.status_code, 200, archived.text)
        self.assertFalse(archived.json()["board"]["enabled"])

        listed = self.client.get("/api/boards", headers=self.headers)
        self.assertEqual(listed.status_code, 200)
        self.assertNotIn("archive-me", [b["id"] for b in listed.json()["boards"]])

        archive_list = self.client.get("/api/boards/archived", headers=self.headers)
        self.assertEqual(archive_list.status_code, 200, archive_list.text)
        self.assertIn("archive-me", [b["id"] for b in archive_list.json()["boards"]])

        detail = self.client.get("/api/boards/archive-me", headers=self.headers)
        self.assertEqual(detail.status_code, 404)

        restored = self.client.post("/api/boards/archive-me/restore", headers=self.headers)
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertTrue(restored.json()["board"]["enabled"])

        listed2 = self.client.get("/api/boards", headers=self.headers)
        ids = [b["id"] for b in listed2.json()["boards"]]
        self.assertIn("archive-me", ids)
        self.assertEqual(ids[-1], "archive-me")

        self.client.delete("/api/boards/archive-me", headers=self.headers)

    def test_presets_list_install_uninstall(self) -> None:
        listed = self.client.get("/api/boards/presets", headers=self.headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        presets = listed.json()["presets"]
        self.assertGreaterEqual(len(presets), 1)
        preset_id = "active-jobs"
        self.assertTrue(any(p["id"] == preset_id for p in presets))

        # Ensure clean slate for this user.
        self.client.delete(f"/api/boards/presets/{preset_id}", headers=self.headers)

        install = self.client.post(
            f"/api/boards/presets/{preset_id}/install", headers=self.headers
        )
        self.assertEqual(install.status_code, 200, install.text)
        self.assertEqual(install.json()["board"]["id"], preset_id)

        boards = self.client.get("/api/boards", headers=self.headers)
        self.assertIn(preset_id, [b["id"] for b in boards.json()["boards"]])

        again = self.client.get("/api/boards/presets", headers=self.headers)
        installed_flag = next(p["installed"] for p in again.json()["presets"] if p["id"] == preset_id)
        self.assertTrue(installed_flag)

        removed = self.client.delete(f"/api/boards/presets/{preset_id}", headers=self.headers)
        self.assertEqual(removed.status_code, 200, removed.text)
        boards2 = self.client.get("/api/boards", headers=self.headers)
        self.assertNotIn(preset_id, [b["id"] for b in boards2.json()["boards"]])


if __name__ == "__main__":
    unittest.main()
