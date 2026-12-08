from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from config import config
from kb_app_api.deps import get_api_user
from kb_app_api.settings_store import get_stt_default_provider
from services.stt_resolve import stt_capabilities

router = APIRouter(prefix="/capabilities", tags=["capabilities"])


@router.get("/stt")
async def get_stt_capabilities(
    _user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, Any]:
    """Which STT backends this host can run (for app / admin settings UI)."""
    stt_default = await get_stt_default_provider(
        env_fallback=getattr(config, "STT_DEFAULT_PROVIDER", "auto"),
    )
    return stt_capabilities(default=stt_default)
