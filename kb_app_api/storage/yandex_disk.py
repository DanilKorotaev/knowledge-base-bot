"""Yandex Disk REST client used by the storage adapter.

Paths in this module are Disk paths like ``/KnowledgeBase``, without the
``disk:`` prefix the API returns.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from kb_app_api.errors import APIError
from kb_app_api.storage import yandex_http
from kb_app_api.storage.binding_store import set_binding_status
from kb_app_api.storage.yandex_oauth import YandexAuthError, access_token_for, refresh_binding

logger = logging.getLogger(__name__)

API = "https://cloud-api.yandex.net/v1/disk"
SYNC_FILE_LIMIT = 30
SYNC_MAX_BYTES = 8 * 1024 * 1024


def normalize_disk_path(path: str) -> str:
    raw = (path or "/").strip()
    if raw.startswith("disk:"):
        raw = raw[5:]
    if not raw.startswith("/"):
        raw = "/" + raw
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise APIError("validation_error", "Некорректный путь на Диске")
    return "/" + "/".join(parts) if parts else "/"


def _display_path(path: str) -> str:
    value = path or "/"
    if value.startswith("disk:"):
        value = value[5:]
    return value or "/"


class YandexDiskError(RuntimeError):
    def __init__(self, status: int, error: str = ""):
        super().__init__(error or f"yandex disk {status}")
        self.status = status
        self.error = error


async def _request(
    binding: dict[str, Any],
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    content: bytes | None = None,
    auth: bool = True,
) -> Any:
    token = await access_token_for(binding) if auth else ""

    async def _once(current: str) -> Any:
        headers = {"Authorization": f"OAuth {current}"} if current else {}
        response = await yandex_http.request(
            method,
            url,
            params=params,
            content=content,
            headers=headers,
        )
        if response.status_code == 401 and auth:
            raise YandexAuthError(401, "unauthorized")
        if response.status_code >= 400:
            error = ""
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    error = str(payload.get("error") or "")
            except Exception:
                error = ""
            raise YandexDiskError(response.status_code, error)
        if response.status_code == 204 or not response.content:
            return {}
        try:
            return response.json()
        except Exception:
            return {"raw": response.content}

    try:
        return await _once(token)
    except YandexAuthError:
        refreshed = await refresh_binding(binding)
        try:
            return await _once(str(refreshed["access_token"]))
        except YandexAuthError as exc:
            await set_binding_status(int(binding["user_id"]), int(binding["id"]), "needs_reauth")
            binding["status"] = "needs_reauth"
            raise APIError(
                "yandex_reauth",
                "Нужно заново разрешить доступ к Яндекс.Диску",
                status_code=401,
            ) from exc


async def list_dir(binding: dict[str, Any], path: str = "/") -> list[dict[str, Any]]:
    disk_path = normalize_disk_path(path)
    payload = await _request(
        binding,
        "GET",
        f"{API}/resources",
        params={"path": disk_path, "limit": 200},
    )
    embedded = payload.get("_embedded") if isinstance(payload, dict) else None
    items = embedded.get("items") if isinstance(embedded, dict) else []
    result: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        result.append(
            {
                "name": item.get("name") or "",
                "path": _display_path(str(item.get("path") or "")),
                "type": "dir" if item.get("type") == "dir" else "file",
                "size": int(item.get("size") or 0),
            }
        )
    return result


async def list_folders(binding: dict[str, Any], path: str = "/") -> list[dict[str, str]]:
    return [
        {"name": item["name"], "path": item["path"]}
        for item in await list_dir(binding, path)
        if item["type"] == "dir"
    ]


async def upload_bytes(binding: dict[str, Any], remote_path: str, content: bytes) -> None:
    disk_path = normalize_disk_path(remote_path)
    slot = await _request(
        binding,
        "GET",
        f"{API}/resources/upload",
        params={"path": disk_path, "overwrite": "true"},
    )
    href = slot.get("href") if isinstance(slot, dict) else ""
    if not href:
        raise YandexDiskError(502, "no_upload_href")
    await _request(binding, "PUT", str(href), content=content, auth=False)


async def download_bytes(binding: dict[str, Any], remote_path: str) -> bytes:
    disk_path = normalize_disk_path(remote_path)
    slot = await _request(
        binding,
        "GET",
        f"{API}/resources/download",
        params={"path": disk_path},
    )
    href = slot.get("href") if isinstance(slot, dict) else ""
    if not href:
        raise YandexDiskError(502, "no_download_href")
    response = await yandex_http.request("GET", str(href))
    if response.status_code >= 400:
        raise YandexDiskError(response.status_code, "download_failed")
    return response.content


async def delete_path(binding: dict[str, Any], remote_path: str) -> None:
    disk_path = normalize_disk_path(remote_path)
    await _request(
        binding,
        "DELETE",
        f"{API}/resources",
        params={"path": disk_path, "permanently": "true"},
    )


async def move_path(binding: dict[str, Any], src: str, dst: str) -> None:
    await _request(
        binding,
        "POST",
        f"{API}/resources/move",
        params={
            "from": normalize_disk_path(src),
            "path": normalize_disk_path(dst),
            "overwrite": "true",
        },
    )


def _remote_file(binding: dict[str, Any], relative: str) -> str:
    root = normalize_disk_path(str(binding.get("remote_root") or "/")).rstrip("/")
    rel = relative.replace("\\", "/").strip().lstrip("/")
    if not rel or ".." in Path(rel).parts:
        raise APIError("validation_error", "Некорректный путь на Диске")
    if root == "/":
        return f"/{rel}"
    return f"{root}/{rel}"


async def push_changes(binding: dict[str, Any], local_dir: Path, changes: list[dict[str, Any]]) -> None:
    """Upload or delete files under the chosen Yandex folder. Last write wins."""
    meta = binding.get("meta") if isinstance(binding.get("meta"), dict) else {}
    if not meta.get("folder_chosen"):
        raise APIError("folder_required", "Сначала выберите папку на Яндекс.Диске")
    if normalize_disk_path(str(binding.get("remote_root") or "/")) == "/":
        raise APIError("folder_required", "Выберите папку базы, а не весь Диск")
    for change in changes:
        relative = str(change.get("path") or "")
        remote = _remote_file(binding, relative)
        local_file = local_dir.joinpath(*Path(relative).parts)
        kind = str(change.get("type") or "")
        if kind == "deleted":
            await delete_path(binding, remote)
            continue
        if not local_file.is_file():
            continue
        payload = local_file.read_bytes()
        if len(payload) > SYNC_MAX_BYTES:
            logger.info("yandex push skipped oversized path=%s", relative)
            continue
        await upload_bytes(binding, remote, payload)


def _safe_name(name: str) -> str:
    cleaned = Path(str(name or "")).name
    if not cleaned or cleaned in {".", ".."} or "/" in cleaned:
        return ""
    return cleaned


async def _download_tree(
    binding: dict[str, Any],
    remote: str,
    local_dir: Path,
    state: dict[str, int],
    seen: set[str],
    depth: int = 0,
) -> None:
    current = normalize_disk_path(remote)
    if current in seen or depth > 8:
        state["skipped"] += 1
        return
    seen.add(current)
    local_dir.mkdir(parents=True, exist_ok=True)
    for item in await list_dir(binding, current):
        name = _safe_name(str(item.get("name") or ""))
        if not name:
            state["skipped"] += 1
            continue
        if item.get("type") == "dir":
            child = normalize_disk_path(str(item.get("path") or f"{current}/{name}"))
            if child == current or child in seen:
                continue
            await _download_tree(binding, child, local_dir / name, state, seen, depth + 1)
            continue
        if state["downloaded"] >= SYNC_FILE_LIMIT or int(item.get("size") or 0) > SYNC_MAX_BYTES:
            state["skipped"] += 1
            continue
        payload = await download_bytes(binding, str(item.get("path") or ""))
        if len(payload) > SYNC_MAX_BYTES:
            state["skipped"] += 1
            continue
        (local_dir / name).write_bytes(payload)
        state["downloaded"] += 1


async def sync_folder(binding: dict[str, Any], local_dir: Path) -> dict[str, Any]:
    """Download the chosen folder, including nested folders, up to the file cap."""
    meta = binding.get("meta") if isinstance(binding.get("meta"), dict) else {}
    if not meta.get("folder_chosen"):
        raise APIError("folder_required", "Сначала выберите папку на Яндекс.Диске")
    remote_root = normalize_disk_path(str(binding.get("remote_root") or "/"))
    if remote_root == "/":
        raise APIError("folder_required", "Выберите папку базы, а не весь Диск")
    state = {"downloaded": 0, "skipped": 0}
    await _download_tree(binding, remote_root, local_dir, state, set())
    logger.info(
        "yandex sync binding_id=%s downloaded=%s skipped=%s",
        binding.get("id"),
        state["downloaded"],
        state["skipped"],
    )
    return {"downloaded": state["downloaded"], "skipped": state["skipped"]}
