"""Yandex Disk OAuth: authorization code, encrypted tokens, refresh.

The browser comes back to the registered redirect with ``code`` and ``state``.
``state`` is the only link to the user, so it is random, short-lived, and
single-use. Tokens stay inside the encrypted binding blob.
"""
from __future__ import annotations

import json
import logging
import secrets
import time
from typing import Any
from urllib.parse import quote

from kb_app_api.errors import APIError
from kb_app_api.nc_token_crypto import decrypt_nc_token, encrypt_nc_token
from kb_app_api.storage import yandex_http
from kb_app_api.storage.binding_store import (
    consume_oauth_state,
    save_oauth_state,
    set_binding_status,
    update_binding_credentials,
    upsert_yandex_binding,
)
from kb_app_api.storage.provider_settings import (
    YandexDiskProviderSettings,
    load_yandex_disk_settings,
)

logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://oauth.yandex.ru/authorize"
TOKEN_URL = "https://oauth.yandex.ru/token"
SCOPES = "cloud_api:disk.read cloud_api:disk.write cloud_api:disk.info"


class YandexAuthError(RuntimeError):
    def __init__(self, status: int, error: str = ""):
        super().__init__(error or f"yandex auth {status}")
        self.status = status
        self.error = error


def _pack(access_token: str, refresh_token: str, expires_in: int) -> str:
    payload = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": int(time.time()) + max(int(expires_in or 0), 0),
    }
    return encrypt_nc_token(json.dumps(payload, separators=(",", ":")))


def unpack_credentials(credentials_enc: str) -> dict[str, Any]:
    data = json.loads(decrypt_nc_token(credentials_enc))
    if not isinstance(data, dict) or not data.get("access_token"):
        raise YandexAuthError(401, "bad_credentials")
    return data


async def _require_settings() -> YandexDiskProviderSettings:
    settings = await load_yandex_disk_settings()
    if not settings.ready():
        raise APIError(
            "yandex_disk_disabled",
            "Яндекс.Диск на этом сервере не настроен",
            status_code=503,
        )
    return settings


def _client_secret(settings: YandexDiskProviderSettings) -> str:
    try:
        return decrypt_nc_token(settings.client_secret_enc)
    except ValueError as exc:
        raise APIError(
            "yandex_disk_disabled",
            "Не удалось прочитать секрет приложения Яндекса",
            status_code=503,
        ) from exc


async def start_oauth(user_id: int) -> dict[str, str]:
    settings = await _require_settings()
    state = secrets.token_urlsafe(32)
    await save_oauth_state(state, user_id)
    authorize_url = (
        f"{AUTHORIZE_URL}?response_type=code"
        f"&client_id={quote(settings.client_id, safe='')}"
        f"&redirect_uri={quote(settings.redirect_uri, safe='')}"
        f"&state={quote(state, safe='')}"
        f"&scope={quote(SCOPES, safe='')}"
    )
    logger.info("yandex oauth started user_id=%s", user_id)
    return {"authorize_url": authorize_url, "state": state}


async def _exchange(settings: YandexDiskProviderSettings, form: dict[str, str]) -> dict[str, Any]:
    secret = _client_secret(settings)
    body = {
        "client_id": settings.client_id,
        "client_secret": secret,
        **form,
    }
    response = await yandex_http.request(
        "POST",
        TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        payload = response.json()
    except Exception:
        payload = {}
    if response.status_code != 200 or not isinstance(payload, dict) or not payload.get("access_token"):
        error = ""
        if isinstance(payload, dict):
            error = str(payload.get("error") or "")
        logger.info("yandex token exchange failed status=%s error=%s", response.status_code, error)
        raise YandexAuthError(response.status_code, error)
    return payload


async def complete_oauth(code: str, state: str, *, expected_user_id: int | None = None) -> dict[str, Any]:
    settings = await _require_settings()
    user_id = await consume_oauth_state(state)
    if user_id is None or (expected_user_id is not None and user_id != expected_user_id):
        raise APIError("invalid_state", "Сессия подключения Яндекса истекла. Начните ещё раз.", status_code=400)
    payload = await _exchange(
        settings,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.redirect_uri,
        },
    )
    binding = await upsert_yandex_binding(
        user_id,
        credentials_enc=_pack(
            str(payload["access_token"]),
            str(payload.get("refresh_token") or ""),
            int(payload.get("expires_in") or 0),
        ),
    )
    logger.info("yandex oauth connected user_id=%s binding_id=%s", user_id, binding.get("id"))
    return binding


async def refresh_binding(binding: dict[str, Any]) -> dict[str, Any]:
    """Refresh tokens and return the updated credential dict. Marks needs_reauth on failure."""
    settings = await _require_settings()
    user_id = int(binding["user_id"])
    binding_id = int(binding["id"])
    try:
        current = unpack_credentials(str(binding.get("credentials_enc") or ""))
        refresh_token = str(current.get("refresh_token") or "")
        if not refresh_token:
            raise YandexAuthError(401, "no_refresh")
        payload = await _exchange(
            settings,
            {"grant_type": "refresh_token", "refresh_token": refresh_token},
        )
    except YandexAuthError as exc:
        await set_binding_status(user_id, binding_id, "needs_reauth")
        binding["status"] = "needs_reauth"
        raise APIError(
            "yandex_reauth",
            "Нужно заново разрешить доступ к Яндекс.Диску",
            status_code=401,
        ) from exc
    packed = _pack(
        str(payload["access_token"]),
        str(payload.get("refresh_token") or refresh_token),
        int(payload.get("expires_in") or 0),
    )
    await update_binding_credentials(user_id, binding_id, credentials_enc=packed, status="active")
    binding["credentials_enc"] = packed
    binding["status"] = "active"
    return unpack_credentials(packed)


async def access_token_for(binding: dict[str, Any]) -> str:
    creds = unpack_credentials(str(binding.get("credentials_enc") or ""))
    if int(creds.get("expires_at") or 0) > int(time.time()) + 30:
        return str(creds["access_token"])
    refreshed = await refresh_binding(binding)
    return str(refreshed["access_token"])
