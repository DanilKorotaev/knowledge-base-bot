from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from kb_app_api.deps import get_api_user
from services.stt_resolve import stt_capabilities

router = APIRouter(prefix="/capabilities", tags=["capabilities"])


@router.get("/stt")
async def get_stt_capabilities(
    _user: Annotated[dict[str, Any], Depends(get_api_user)],
) -> dict[str, Any]:
    """Which STT backends this host can run (for app settings UI)."""
    return stt_capabilities()
