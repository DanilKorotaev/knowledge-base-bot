"""Union layout: route a change to one disk, and move a vault once."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path


class UnionLayoutTests(unittest.TestCase):
    def test_route_sends_each_tree_to_its_disk(self) -> None:
        from kb_app_api.storage.union import NEXTCLOUD_SUBDIR, route_changes
        bindings = [
            {"provider": "nextcloud", "status": "active", "local_subdir": NEXTCLOUD_SUBDIR},
            {
                "provider": "yandex_disk",
                "status": "active",
                "local_subdir": "workspaces/yandex-disk",
            },
        ]
        groups = route_changes(
            [
                {"path": "workspaces/yandex-disk/note.md", "type": "modified"},
                {"path": "workspaces/nextcloud/HealthData/a.json", "type": "modified"},
                {"path": "README.md", "type": "modified"},
                {"path": ".kb_app_api_uploads/1/agent/a.png", "type": "created"},
            ],
            bindings,
        )
        by_provider = {row["provider"]: changes for row, changes in groups}
        self.assertEqual(by_provider["yandex_disk"][0]["path"], "note.md")
        self.assertEqual(by_provider["nextcloud"][0]["path"], "HealthData/a.json")
        self.assertNotIn("readme", {row["provider"] for row, _ in groups})
        self.assertEqual(set(by_provider), {"yandex_disk", "nextcloud"})

    def test_migrate_moves_the_old_root_and_leaves_uploads(self) -> None:
        from kb_app_api.storage.union import NEXTCLOUD_SUBDIR, migrate_vault_tree
        with tempfile.TemporaryDirectory() as raw:
            vault = Path(raw)
            (vault / "HealthData").mkdir()
            (vault / "HealthData" / "a.json").write_text("{}", encoding="utf-8")
            (vault / ".kb_app_api_uploads").mkdir()
            (vault / "workspaces" / "yandex-disk").mkdir(parents=True)
            (vault / "workspaces" / "yandex-disk" / "note.md").write_text("n", encoding="utf-8")

            moved = migrate_vault_tree(vault)
            self.assertEqual(moved, ["HealthData"])
            self.assertTrue((vault / NEXTCLOUD_SUBDIR / "HealthData" / "a.json").is_file())
            self.assertTrue((vault / ".kb_app_api_uploads").is_dir())
            self.assertTrue((vault / "workspaces" / "yandex-disk" / "note.md").is_file())
            self.assertIn("workspaces/nextcloud/", (vault / "README.md").read_text(encoding="utf-8"))
            self.assertEqual(migrate_vault_tree(vault), [])

    def test_prefix_skips_paths_that_already_name_a_disk(self) -> None:
        from kb_app_api.storage.union import NEXTCLOUD_SUBDIR, prefix_stored_path, rewrite_definition
        self.assertEqual(prefix_stored_path("HealthData"), f"{NEXTCLOUD_SUBDIR}/HealthData")
        self.assertEqual(prefix_stored_path("workspaces/yandex-disk/a"), "workspaces/yandex-disk/a")
        definition = rewrite_definition({"path": "HealthData", "sources": [{"path": "workspaces/yandex-disk"}]})
        self.assertEqual(definition["path"], f"{NEXTCLOUD_SUBDIR}/HealthData")
        self.assertEqual(definition["sources"][0]["path"], "workspaces/yandex-disk")


if __name__ == "__main__":
    unittest.main()
