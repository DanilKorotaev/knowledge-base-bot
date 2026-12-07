from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from kb_app_api.deps import get_api_user
from kb_app_api.errors import APIError
from kb_app_api.health_paths import validate_health_data_relative
from services.stt_resolve import normalize_stt_provider
from utils.db_helpers import get_db

router = APIRouter(prefix="/me", tags=["me"])


class UserSettingsResponse(BaseModel):
    health_data_relative: str = Field(
        ..., description="Relative folder under the vault for Health JSON exports"
    )
    stt_provider: str = Field(
        ...,
        description="Preferred speech-to-text provider: auto | whisper | gigaam",
    )


class PatchUserSettingsBody(BaseModel):
    health_data_relative: str | None = Field(
        default=None,
        description="Relative folder under the vault (no leading slash, no ..)",
    )
    stt_provider: str | None = Field(
        default=None,
        description="Preferred STT provider: auto | whisper | gigaam",
    )


async def _settings_response(user_id: int) -> UserSettingsResponse:
    db = await get_db()
    relative = await db.get_user_health_data_relative(user_id)
    stt = await db.get_user_stt_provider(user_id)
    return UserSettingsResponse(health_data_relative=relative, stt_provider=stt)


@router.get("/settings", response_model=UserSettingsResponse)
async def get_user_settings(
    user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> UserSettingsResponse:
    return await _settings_response(int(user["id"]))


@router.patch("/settings", response_model=UserSettingsResponse)
async def patch_user_settings(
    user: Annotated[dict[str, Any], Depends(get_api_user)],
    body: PatchUserSettingsBody,
) -> UserSettingsResponse:
    if body.health_data_relative is None and body.stt_provider is None:
        raise APIError(
            "validation_error",
            "Нужно передать health_data_relative и/или stt_provider",
            detail="health_data_relative|stt_provider",
        )

    db = await get_db()
    user_id = int(user["id"])

    if body.health_data_relative is not None:
        try:
            validated = validate_health_data_relative(body.health_data_relative)
        except ValueError as exc:
            raise APIError(
                "validation_error",
                "Некорректный health_data_relative",
                detail=str(exc),
            ) from exc
        await db.set_user_health_data_relative(user_id, validated)

    if body.stt_provider is not None:
        try:
            stt = normalize_stt_provider(body.stt_provider)
        except ValueError as exc:
            raise APIError(
                "validation_error",
                "Некорректный stt_provider",
                detail=str(exc),
            ) from exc
        await db.set_user_stt_provider(user_id, stt)

    return await _settings_response(user_id)
