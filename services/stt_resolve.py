"""STT provider resolution: whisper | gigaam | auto."""
from __future__ import annotations

from typing import Any, Optional

from config import config
from services.gigaam_service import probe_gigaam

VALID_STT_PROVIDERS = frozenset({"auto", "whisper", "gigaam"})


def normalize_stt_provider(raw: Optional[str], *, default: str = "auto") -> str:
    value = (raw or default or "auto").strip().lower()
    if value not in VALID_STT_PROVIDERS:
        raise ValueError(f"stt_provider must be one of: {', '.join(sorted(VALID_STT_PROVIDERS))}")
    return value


def whisper_available() -> bool:
    return bool(config.OPENAI_API_KEY)


def stt_capabilities(*, default: Optional[str] = None) -> dict[str, Any]:
    whisper = {
        "id": "whisper",
        "available": whisper_available(),
        "offline": False,
    }
    if not whisper["available"]:
        whisper["reason"] = "OPENAI_API_KEY missing"

    gigaam = probe_gigaam()
    resolved_default = normalize_stt_provider(
        default if default is not None else getattr(config, "STT_DEFAULT_PROVIDER", "auto"),
        default="auto",
    )
    return {
        "providers": [whisper, gigaam],
        "default": resolved_default,
        "fallback_to_whisper": bool(
            getattr(config, "STT_GIGAAM_FALLBACK_TO_WHISPER", True)
        ),
    }


def coalesce_stt_preference(
    user_pref: Optional[str],
    *,
    server_default: Optional[str] = None,
) -> str:
    """User override wins; ``auto`` falls through to server/env default."""
    user = normalize_stt_provider(user_pref or "auto", default="auto")
    if user != "auto":
        return user
    return normalize_stt_provider(
        server_default or getattr(config, "STT_DEFAULT_PROVIDER", "auto"),
        default="auto",
    )


def resolve_stt_provider(
    preferred: Optional[str],
    *,
    language: Optional[str] = None,
) -> str:
    """
    Choose concrete provider id: whisper | gigaam.

    ``preferred`` is user/server preference (auto|whisper|gigaam).
    """
    pref = normalize_stt_provider(
        preferred or getattr(config, "STT_DEFAULT_PROVIDER", "auto"),
        default="auto",
    )
    caps = stt_capabilities()
    by_id = {p["id"]: p for p in caps["providers"]}
    gigaam_ok = bool(by_id.get("gigaam", {}).get("available"))
    whisper_ok = bool(by_id.get("whisper", {}).get("available"))

    if pref == "whisper":
        if not whisper_ok:
            raise RuntimeError("Whisper unavailable (OPENAI_API_KEY missing)")
        return "whisper"

    if pref == "gigaam":
        if gigaam_ok:
            return "gigaam"
        if caps.get("fallback_to_whisper") and whisper_ok:
            return "whisper"
        raise RuntimeError("GigaAM unavailable and Whisper fallback disabled/unavailable")

    # auto
    lang = (language or "").strip().lower()
    prefer_gigaam = (not lang) or lang.startswith("ru") or lang in ("russian", "auto", "unknown")
    if prefer_gigaam and gigaam_ok:
        return "gigaam"
    if whisper_ok:
        return "whisper"
    if gigaam_ok:
        return "gigaam"
    raise RuntimeError("No STT provider available")
