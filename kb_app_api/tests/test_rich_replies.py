"""Tests for kb-rich-v1 trailer parse and artifact path allowlist."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from kb_app_api.rich_replies.apply import apply_rich_reply, resolve_artifact_path
from kb_app_api.rich_replies.parse import parse_kb_rich_v1


class TestParseKbRichV1(unittest.TestCase):
    def test_no_trailer(self) -> None:
        text = "Just Markdown.\n"
        parsed = parse_kb_rich_v1(text)
        self.assertEqual(parsed.content, text)
        self.assertFalse(parsed.had_trailer)
        self.assertEqual(parsed.artifacts, [])
        self.assertIsNone(parsed.structured_ui)

    def test_strips_artifacts_trailer(self) -> None:
        reply = (
            "Смотри превью.\n\n"
            "```kb-rich-v1\n"
            '{"artifacts":[{"path":".kb_app_api_uploads/9/agent/a.png","role":"image","alt":"A"}],'
            '"structured_ui":null}\n'
            "```\n"
        )
        parsed = parse_kb_rich_v1(reply)
        self.assertEqual(parsed.content, "Смотри превью.")
        self.assertTrue(parsed.had_trailer)
        self.assertIsNone(parsed.parse_error)
        self.assertEqual(len(parsed.artifacts), 1)
        self.assertEqual(parsed.artifacts[0].path, ".kb_app_api_uploads/9/agent/a.png")
        self.assertEqual(parsed.artifacts[0].role, "image")
        self.assertEqual(parsed.artifacts[0].alt, "A")
        self.assertIsNone(parsed.structured_ui)

    def test_invalid_json_still_strips(self) -> None:
        reply = "Hi\n\n```kb-rich-v1\n{not-json\n```\n"
        parsed = parse_kb_rich_v1(reply)
        self.assertEqual(parsed.content, "Hi")
        self.assertTrue(parsed.had_trailer)
        self.assertIsNotNone(parsed.parse_error)
        self.assertEqual(parsed.artifacts, [])

    def test_structured_ui_screen_wrapper(self) -> None:
        reply = (
            "Ok\n\n```kb-rich-v1\n"
            '{"artifacts":[],"structured_ui":{"schema_version":1,'
            '"screen":{"type":"vstack","id":"root","children":['
            '{"type":"button","id":"ok","label":"Ок"}]}}}\n'
            "```"
        )
        parsed = parse_kb_rich_v1(reply)
        self.assertTrue(parsed.had_trailer)
        self.assertIsNone(parsed.parse_error)
        assert parsed.structured_ui is not None
        self.assertEqual(parsed.structured_ui["schema_version"], 1)
        self.assertEqual(parsed.structured_ui["screen"]["type"], "vstack")

    def test_photo_role_normalized_to_image(self) -> None:
        reply = (
            "x\n\n```kb-rich-v1\n"
            '{"artifacts":[{"path":".kb_app_api_uploads/1/agent/x.png","role":"photo"}]}\n'
            "```"
        )
        parsed = parse_kb_rich_v1(reply)
        self.assertEqual(parsed.artifacts[0].role, "image")

    def test_trailer_with_glued_followup_text(self) -> None:
        reply = (
            "Смотри превью.\n\n"
            "```kb-rich-v1\n"
            '{"artifacts":[{"path":".kb_app_api_uploads/9/agent/a.png","role":"image"}]}\n'
            "```"
            "Live-export не успел."
        )
        parsed = parse_kb_rich_v1(reply)
        self.assertTrue(parsed.had_trailer)
        self.assertIsNone(parsed.parse_error)
        self.assertEqual(len(parsed.artifacts), 1)
        self.assertIn("Смотри превью.", parsed.content)
        self.assertIn("Live-export не успел.", parsed.content)
        self.assertNotIn("kb-rich-v1", parsed.content)


class TestResolveArtifactPath(unittest.TestCase):
    def test_allows_session_uploads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / ".kb_app_api_uploads" / "42" / "agent" / "p.png"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
            resolved = resolve_artifact_path(
                kb_root=root,
                session_id=42,
                relative_path=".kb_app_api_uploads/42/agent/p.png",
            )
            self.assertEqual(resolved, target.resolve())

    def test_rejects_traversal_and_other_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            other = root / ".kb_app_api_uploads" / "99" / "agent" / "x.png"
            other.parent.mkdir(parents=True)
            other.write_bytes(b"data")
            with self.assertRaises(ValueError):
                resolve_artifact_path(
                    kb_root=root,
                    session_id=42,
                    relative_path=".kb_app_api_uploads/42/agent/../../99/agent/x.png",
                )
            with self.assertRaises(ValueError):
                resolve_artifact_path(
                    kb_root=root,
                    session_id=42,
                    relative_path=".kb_app_api_uploads/99/agent/x.png",
                )


class TestApplyRichReply(unittest.IsolatedAsyncioTestCase):
    async def test_registers_png_attachment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png = root / ".kb_app_api_uploads" / "7" / "agent" / "ring.png"
            png.parent.mkdir(parents=True)
            png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

            parsed = parse_kb_rich_v1(
                "preview\n\n```kb-rich-v1\n"
                '{"artifacts":[{"path":".kb_app_api_uploads/7/agent/ring.png","role":"image"}]}\n'
                "```"
            )
            db = MagicMock()
            db.add_attachment = AsyncMock(return_value={"id": 1})
            db.set_message_structured_ui = AsyncMock()

            stats = await apply_rich_reply(
                db=db,
                session_id=7,
                message_id=100,
                kb_root=root,
                parsed=parsed,
                apply_structured_ui=True,
            )
            self.assertEqual(stats["attachments"], 1)
            self.assertFalse(stats["structured_ui"])
            db.add_attachment.assert_awaited_once()
            kwargs = db.add_attachment.await_args.kwargs
            self.assertEqual(kwargs["file_type"], "photo")
            self.assertEqual(kwargs["message_id"], 100)
            self.assertEqual(kwargs["session_id"], 7)
            db.set_message_structured_ui.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
