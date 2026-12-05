"""Telegram OpenID Connect login for the website.

The browser goes to oauth.telegram.org and comes back with a code. We issue
our own session only when that Telegram account is already linked to an app user.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import socket
import time
from typing import Any
from urllib.parse import quote, urlencode, urlparse, urlunparse

import httpx
import jwt
from fastapi.responses import RedirectResponse

from config import config
from kb_app_api.errors import APIError

logger = logging.getLogger(__name__)

COOKIE = "kb_tg_oidc"
ISSUER = "https://oauth.telegram.org"
AUTH_URL = "https://oauth.telegram.org/auth"
TOKEN_URL = "https://oauth.telegram.org/token"
JWKS_URL = "https://oauth.telegram.org/.well-known/jwks.json"
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]{0,63}$")
_BLOCKED_SCHEMES = frozenset({"http", "https", "javascript", "data", "file", "blob", "about"})
_ERRORS = frozenset({"link", "denied", "failed", "unavailable"})
_used_handoffs: dict[str, float] = {}


def configured() -> bool:
    return bool((config.TELEGRAM_OIDC_CLIENT_ID or "").strip() and (config.TELEGRAM_OIDC_CLIENT_SECRET or "").strip())


def app_scheme() -> str | None:
    """Scheme from server config only. A query parameter must not choose it."""
    raw = (getattr(config, "KB_APP_OIDC_APP_SCHEME", None) or "").strip().lower()
    if not raw or raw in _BLOCKED_SCHEMES or not _SCHEME_RE.fullmatch(raw):
        return None
    return raw


def app_login_available() -> bool:
    return configured() and app_scheme() is not None


def redirect_uri() -> str:
    explicit = (getattr(config, "TELEGRAM_OIDC_REDIRECT_URI", None) or "").strip()
    if explicit:
        return explicit
    base = (config.KB_APP_PUBLIC_BASE_URL or "").rstrip("/")
    if base:
        return f"{base}/api/auth/telegram/callback"
    return "https://kbapp.coredan.ru/api/auth/telegram/callback"


def _sign(payload: dict[str, Any]) -> str:
    token = jwt.encode(payload, _cookie_secret(), algorithm="HS256")
    return token if isinstance(token, str) else token.decode()


def _cookie_secret() -> str:
    secret = (config.KB_APP_JWT_SECRET or "").strip()
    if not secret:
        raise APIError("server_error", "Вход через Telegram не настроен", status_code=503)
    return secret


def begin_login(client: str = "") -> RedirectResponse:
    native = client == "app"
    if not configured() or (native and not app_scheme()):
        return RedirectResponse("/app/#tg_error=unavailable", status_code=302)
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    now = int(time.time())
    cookie = _sign({
        "typ": "tg_oidc",
        "client": "app" if native else "web",
        "state": state,
        "nonce": nonce,
        "verifier": verifier,
        "iat": now,
        "exp": now + 600,
    })
    query = urlencode({
        "client_id": str(config.TELEGRAM_OIDC_CLIENT_ID).strip(),
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": "openid profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    response = RedirectResponse(f"{AUTH_URL}?{query}", status_code=302)
    response.set_cookie(
        COOKIE,
        cookie,
        max_age=600,
        httponly=True,
        secure=redirect_uri().startswith("https://"),
        samesite="lax",
        path="/",
    )
    return response


def _read_cookie(raw: str | None) -> dict[str, Any]:
    if not raw:
        raise APIError("unauthorized", "Сессия входа истекла", status_code=401)
    try:
        payload = jwt.decode(raw, _cookie_secret(), algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise APIError("unauthorized", "Сессия входа истекла", status_code=401) from exc
    if payload.get("typ") != "tg_oidc":
        raise APIError("unauthorized", "Сессия входа истекла", status_code=401)
    return payload


def error_redirect(code: str, cookie: str | None = None) -> RedirectResponse:
    response = RedirectResponse(_finish_target(_client_of(cookie), error=code), status_code=302)
    response.delete_cookie(COOKIE, path="/")
    return response


async def finish_login(*, code: str, state: str, cookie: str | None) -> RedirectResponse:
    try:
        pending = _read_cookie(cookie)
    except APIError:
        return error_redirect("failed")
    if not code or not state or not _same(str(pending.get("state") or ""), state):
        return error_redirect("failed", cookie)
    try:
        claims = await _exchange(code, str(pending["verifier"]), str(pending["nonce"]))
        user = await _linked_user(claims)
    except APIError as exc:
        logger.info("telegram oidc login rejected: %s", exc.code)
        return error_redirect("link" if exc.code == "link_required" else "failed", cookie)
    except Exception:
        logger.exception("telegram oidc login failed")
        return error_redirect("failed", cookie)

    now = int(time.time())
    handoff = _sign({
        "typ": "tg_handoff",
        "sub": str(user["id"]),
        "jti": secrets.token_urlsafe(18),
        "iat": now,
        "exp": now + 60,
    })
    response = RedirectResponse(
        _finish_target(str(pending.get("client") or "web"), handoff=handoff),
        status_code=302,
    )
    response.delete_cookie(COOKIE, path="/")
    return response


def _client_of(cookie: str | None) -> str:
    if not cookie:
        return "web"
    try:
        client = str(_read_cookie(cookie).get("client") or "web")
    except APIError:
        return "web"
    return "app" if client == "app" else "web"


def _finish_target(client: str, *, handoff: str = "", error: str = "") -> str:
    code = error if error in _ERRORS else "failed"
    if client == "app":
        scheme = app_scheme()
        if scheme and handoff:
            return f"{scheme}://telegram-auth?handoff={quote(handoff, safe='')}"
        if scheme:
            return f"{scheme}://telegram-auth?error={code}"
        code = "unavailable"
    if handoff:
        return f"/app/#tg={quote(handoff, safe='')}"
    return f"/app/#tg_error={code}"


def _telegram_proxy() -> str | None:
    """SOCKS the bot already uses. On the host, host.docker.internal is just 127.0.0.1:1080."""
    raw = (getattr(config, "TELEGRAM_PROXY", None) or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    host = parsed.hostname or ""
    if host == "host.docker.internal":
        try:
            socket.getaddrinfo(host, parsed.port or 1080)
        except socket.gaierror:
            port = parsed.port or 1080
            auth = ""
            if parsed.username:
                auth = parsed.username
                if parsed.password:
                    auth += f":{parsed.password}"
                auth += "@"
            parsed = parsed._replace(netloc=f"{auth}127.0.0.1:{port}")
            return urlunparse(parsed)
    return raw


async def _exchange(code: str, verifier: str, nonce: str) -> dict[str, Any]:
    client_id = str(config.TELEGRAM_OIDC_CLIENT_ID).strip()
    proxy = _telegram_proxy()
    async with httpx.AsyncClient(timeout=20, proxy=proxy) as client:
        token_response = await client.post(
            TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri(),
                "client_id": client_id,
                "code_verifier": verifier,
            },
            auth=(client_id, str(config.TELEGRAM_OIDC_CLIENT_SECRET).strip()),
        )
        if token_response.status_code != 200:
            logger.warning("telegram token endpoint returned %s", token_response.status_code)
            raise APIError("unauthorized", "Telegram не подтвердил вход", status_code=401)
        id_token = (token_response.json() or {}).get("id_token")
        if not id_token:
            raise APIError("unauthorized", "Telegram не подтвердил вход", status_code=401)
        signing_key = await _signing_key(client, id_token)
    claims = jwt.decode(
        id_token,
        signing_key,
        algorithms=["RS256"],
        audience=client_id,
        issuer=ISSUER,
    )
    if not _same(str(claims.get("nonce") or ""), nonce):
        raise APIError("unauthorized", "Telegram не подтвердил вход", status_code=401)
    return claims


async def _signing_key(client: httpx.AsyncClient, token: str):
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")
    response = await client.get(JWKS_URL)
    if response.status_code != 200:
        raise APIError("unauthorized", "Telegram не подтвердил вход", status_code=401)
    for item in response.json().get("keys") or []:
        if kid and item.get("kid") != kid:
            continue
        return jwt.PyJWK.from_dict(item).key
    raise APIError("unauthorized", "Telegram не подтвердил вход", status_code=401)


async def _linked_user(claims: dict[str, Any]) -> dict[str, Any]:
    from kb_app_api.telegram_link import telegram_linked
    from utils.db_helpers import get_db

    raw_id = claims.get("id") or claims.get("sub")
    try:
        telegram_id = int(raw_id)
    except (TypeError, ValueError) as exc:
        raise APIError("unauthorized", "Telegram не подтвердил вход", status_code=401) from exc
    db = await get_db()
    user = await db.get_user_by_telegram_id(telegram_id)
    if not user or not user.get("login") or not telegram_linked(user):
        raise APIError("link_required", "Telegram не привязан", status_code=403)
    if user.get("is_allowed") is False:
        raise APIError("forbidden", "Аккаунт отключён", status_code=403)
    return user


def take_handoff(token: str) -> int:
    _purge_handoffs()
    try:
        payload = jwt.decode(token, _cookie_secret(), algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise APIError("unauthorized", "Вход через Telegram истёк", status_code=401) from exc
    if payload.get("typ") != "tg_handoff":
        raise APIError("unauthorized", "Вход через Telegram истёк", status_code=401)
    jti = str(payload.get("jti") or "")
    if not jti or jti in _used_handoffs:
        raise APIError("unauthorized", "Вход через Telegram уже использован", status_code=401)
    _used_handoffs[jti] = float(payload.get("exp") or 0)
    try:
        return int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise APIError("unauthorized", "Вход через Telegram истёк", status_code=401) from exc


def _purge_handoffs() -> None:
    now = time.time()
    stale = [key for key, exp in _used_handoffs.items() if exp < now]
    for key in stale:
        _used_handoffs.pop(key, None)


def _same(left: str, right: str) -> bool:
    left_b = left.encode()
    right_b = right.encode()
    if len(left_b) != len(right_b):
        return False
    return secrets.compare_digest(left_b, right_b)
