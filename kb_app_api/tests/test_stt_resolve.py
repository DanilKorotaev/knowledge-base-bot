"""Unit tests for STT provider resolution (no real GigaAM/Whisper)."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from services.stt_resolve import normalize_stt_provider, resolve_stt_provider, stt_capabilities


class TestSttResolve(unittest.TestCase):
    def test_normalize_rejects_unknown(self) -> None:
        with self.assertRaises(ValueError):
            normalize_stt_provider("vosk")

    def test_capabilities_whisper_without_key(self) -> None:
        with patch("services.stt_resolve.config") as cfg, patch(
            "services.stt_resolve.probe_gigaam",
            return_value={
                "id": "gigaam",
                "available": False,
                "offline": True,
                "enabled": False,
                "reason": "disabled",
            },
        ):
            cfg.OPENAI_API_KEY = None
            cfg.STT_DEFAULT_PROVIDER = "auto"
            cfg.STT_GIGAAM_FALLBACK_TO_WHISPER = True
            caps = stt_capabilities()
        whisper = next(p for p in caps["providers"] if p["id"] == "whisper")
        self.assertFalse(whisper["available"])

    def test_auto_prefers_gigaam_when_available(self) -> None:
        with patch(
            "services.stt_resolve.stt_capabilities",
            return_value={
                "providers": [
                    {"id": "whisper", "available": True},
                    {"id": "gigaam", "available": True},
                ],
                "default": "auto",
                "fallback_to_whisper": True,
            },
        ):
            self.assertEqual(resolve_stt_provider("auto", language="ru"), "gigaam")
            self.assertEqual(resolve_stt_provider("auto", language="en"), "whisper")

    def test_gigaam_preference_falls_back(self) -> None:
        with patch(
            "services.stt_resolve.stt_capabilities",
            return_value={
                "providers": [
                    {"id": "whisper", "available": True},
                    {"id": "gigaam", "available": False},
                ],
                "default": "auto",
                "fallback_to_whisper": True,
            },
        ):
            self.assertEqual(resolve_stt_provider("gigaam"), "whisper")

    def test_coalesce_user_overrides_server(self) -> None:
        from services.stt_resolve import coalesce_stt_preference

        self.assertEqual(
            coalesce_stt_preference("whisper", server_default="gigaam"),
            "whisper",
        )
        self.assertEqual(
            coalesce_stt_preference("auto", server_default="gigaam"),
            "gigaam",
        )


if __name__ == "__main__":
    unittest.main()
