from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from kb_app_api.client_metadata import build_agent_context, structured_ui_allowed_from_headers
from kb_app_api.deps import get_api_user
from kb_app_api.errors import APIError
from kb_app_api.message_enrichment import enrich_session_messages
from kb_app_api.session_access import parse_session_id, require_session_for_user
from kb_app_api.transcription_cache import (
    transcription_cache,
    validate_client_transcription_id,
)
from kb_app_api.user_ids import telegram_id_for_jobs
from kb_app_api.vault_paths import resolve_agent_kb_root
from kb_app_api.voice_errors import transcription_user_message
from config import config
from kb_app_api.settings_store import get_stt_default_provider
from services.query_processing_service import QueryProcessingService
from services.stt_resolve import coalesce_stt_preference
from services.transcription_service import TranscriptionService
from utils.db_helpers import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/query", tags=["voice"])


async def _preferred_stt_for_user(user_id: int) -> str:
    db = await get_db()
    user_pref = await db.get_user_stt_provider(user_id)
    server_default = await get_stt_default_provider(
        env_fallback=getattr(config, "STT_DEFAULT_PROVIDER", "auto"),
    )
    return coalesce_stt_preference(user_pref, server_default=server_default)


def _stt_meta(result: dict[str, Any]) -> dict[str, Any]:
    meta = {
        "provider": result.get("provider") or "whisper",
    }
    for key in ("backend", "duration_ms", "fallback_reason", "requested_provider", "language"):
        if result.get(key) is not None:
            meta[key] = result[key]
    return meta


async def _transcribe_audio_bytes(
    data: bytes,
    filename: str | None,
    *,
    preferred_provider: Optional[str] = None,
) -> dict[str, Any]:
    """STT (+ optional polish); raises APIError on empty or failure.

    Returns ``{"transcription": str, "stt": {...}}``.
    """
    if len(data) == 0:
        raise APIError(
            "validation_error",
            "Нужен непустой файл audio",
            detail="audio",
        )
    suf = Path(filename or "audio.m4a").suffix
    if not suf or len(suf) > 8:
        suf = ".m4a"
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suf, delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        ts = TranscriptionService()
        result = await ts.transcribe(
            tmp_path,
            preferred_provider=preferred_provider,
        )
        raw = (result.get("text") or "").strip()
        language = result.get("language")
        if not raw:
            raise APIError(
                "transcription_empty",
                "Speech was not recognized in the recording.",
                status_code=422,
            )
        if TranscriptionService.should_polish(result):
            text = await TranscriptionService.polish_transcription_simple(raw, language)
        else:
            text = raw
        return {
            "transcription": text,
            "stt": _stt_meta(result),
        }
    except APIError:
        raise
    except Exception as e:
        logger.exception("STT / полировка (KB App API): %s", e)
        raise APIError(
            "transcription_failed",
            transcription_user_message(e),
            status_code=502,
            detail=str(e),
        ) from e
    finally:
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)


@router.post("/voice/transcribe")
async def transcribe_voice(
    user: Annotated[dict[str, Any], Depends(get_api_user)],
    audio: UploadFile = File(...),
    client_transcription_id: str = Form(default=""),
) -> dict[str, Any]:
    """STT + optional polish (no session write / Cursor).

    Optional ``client_transcription_id`` makes the call idempotent per user:
    retries reuse a ready result or join an in-flight STT run.
    """
    try:
        client_id = validate_client_transcription_id(client_transcription_id)
    except ValueError as exc:
        raise APIError(
            "validation_error",
            "Invalid client_transcription_id",
            detail="client_transcription_id",
        ) from exc

    data = await audio.read()
    filename = audio.filename
    preferred = await _preferred_stt_for_user(int(user["id"]))

    async def _run() -> dict[str, Any]:
        return await _transcribe_audio_bytes(
            data,
            filename,
            preferred_provider=preferred,
        )

    if client_id:
        payload = await transcription_cache.get_or_run(
            int(user["id"]),
            client_id,
            _run,
        )
    else:
        payload = await _run()

    # Back-compat: older cache entries may be plain strings.
    if isinstance(payload, str):
        return {"transcription": payload, "stt": {"provider": "unknown"}}
    return payload


@router.post("/voice")
async def voice_query(
    request: Request,
    user: Annotated[dict[str, Any], Depends(get_api_user)],
    audio: UploadFile | None = File(default=None),
    session_id: str = Form(default=""),
    use_knowledge_base: str = Form(default="true"),
    transcription_hint: str | None = Form(default=None),
) -> dict[str, Any]:
    """
    Multipart: поле `audio` (STT), либо текст из `transcription_hint`.
    Дальше — тот же пайплайн, что у `POST .../messages` (Cursor / режим без KB).
    """
    if not session_id.strip():
        raise APIError("validation_error", "Нужно поле session_id", detail="session_id")

    sid = parse_session_id(session_id)
    await require_session_for_user(sid, user["id"])

    use_kb = str(use_knowledge_base).lower() in ("1", "true", "yes", "on")
    tid = telegram_id_for_jobs(user)
    allow_sui = structured_ui_allowed_from_headers(request.headers)

    text_for_pipeline: str
    transcription_out: str
    stt_meta: dict[str, Any] | None = None

    if audio is not None:
        data = await audio.read()
    else:
        data = b""

    if len(data) > 0:
        if audio is None:
            raise APIError("validation_error", "Нужен файл audio", detail="audio")
        preferred = await _preferred_stt_for_user(int(user["id"]))
        payload = await _transcribe_audio_bytes(
            data,
            audio.filename,
            preferred_provider=preferred,
        )
        text_for_pipeline = payload["transcription"]
        transcription_out = text_for_pipeline
        stt_meta = payload.get("stt")
    elif transcription_hint and transcription_hint.strip():
        text_for_pipeline = transcription_hint.strip()
        transcription_out = text_for_pipeline
    else:
        raise APIError(
            "validation_error",
            "Нужен непустой файл audio или поле transcription_hint",
            detail="audio|transcription_hint",
        )

    try:
        qps = QueryProcessingService()
        await qps.process_query_for_api(
            text_for_pipeline,
            sid,
            tid,
            use_knowledge_base=use_kb,
            allow_structured_ui=allow_sui,
            kb_path=resolve_agent_kb_root(user),
            agent_context=build_agent_context(
                channel="app",
                user_id=int(user["id"]),
                session_id=sid,
                client_meta=getattr(request.state, "client_meta", None) or {},
                user=user,
            ),
            kb_user_id=int(user["id"]),
        )
    except RuntimeError as e:
        raise APIError("processing_error", str(e), status_code=500) from e

    db = await get_db()
    all_msgs = await db.get_session_messages(sid)
    enriched = await enrich_session_messages(sid, all_msgs)
    out: dict[str, Any] = {
        "messages": enriched,
        "transcription": transcription_out,
    }
    if stt_meta is not None:
        out["stt"] = stt_meta
    return out
