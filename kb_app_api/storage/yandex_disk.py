"""Yandex Disk REST client used by the storage adapter.

Paths in this module are Disk paths like ``/KnowledgeBase``, without the
``disk:`` prefix the API returns.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from kb_app_api.errors import APIError
from kb_app_api.storage import yandex_http
from kb_app_api.storage.binding_store import set_binding_status
from kb_app_api.storage.yandex_oauth import YandexAuthError, access_token_for, refresh_binding

logger = logging.getLogger(__name__)

API = "https://cloud-api.yandex.net/v1/disk"
_PAGE = 200


_LOCAL_GRACE_SECONDS = 600


async def sync_limits() -> tuple[int | None, int | None]:
    """Optional caps from the admin setting: max files, max bytes per file.

    ``None`` means unlimited. Empty admin fields stay unlimited.
    """
    from kb_app_api.storage.provider_settings import load_yandex_disk_settings

    settings = await load_yandex_disk_settings()
    return settings.max_files, settings.max_bytes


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
    result: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    offset = 0
    while True:
        payload = await _request(
            binding,
            "GET",
            f"{API}/resources",
            params={"path": disk_path, "limit": _PAGE, "offset": offset},
        )
        embedded = payload.get("_embedded") if isinstance(payload, dict) else None
        items = embedded.get("items") if isinstance(embedded, dict) else []
        page = [item for item in items or [] if isinstance(item, dict)]
        added = 0
        for item in page:
            path = _display_path(str(item.get("path") or ""))
            if path in seen_paths:
                continue
            seen_paths.add(path)
            added += 1
            result.append(
                {
                    "name": item.get("name") or "",
                    "path": path,
                    "type": "dir" if item.get("type") == "dir" else "file",
                    "size": int(item.get("size") or 0),
                }
            )
        if added == 0 or len(page) < _PAGE:
            break
        offset += len(page)
    return result


def single_folder_name(name: str) -> str:
    raw = (name or "").strip()
    if not raw or raw in {".", ".."} or "/" in raw or "\\" in raw:
        raise APIError("validation_error", "Некорректное имя папки")
    return raw


def child_disk_path(parent: str, name: str) -> str:
    folder = single_folder_name(name)
    root = normalize_disk_path(parent)
    if root == "/":
        return f"/{folder}"
    return f"{root}/{folder}"


async def create_folder(binding: dict[str, Any], parent: str, name: str) -> str:
    """Create one folder on the Disk. An existing folder is a 409."""
    path = child_disk_path(parent, name)
    try:
        await _request(binding, "PUT", f"{API}/resources", params={"path": path})
    except YandexDiskError as exc:
        if exc.status == 409:
            raise APIError("folder_exists", "Такая папка уже есть", status_code=409) from exc
        raise
    return path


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
    response = await yandex_http.request("GET", str(href), timeout=None, follow_redirects=True)
    if response.status_code >= 300:
        raise YandexDiskError(response.status_code, "download_failed")
    return response.content


async def download_to_path(binding: dict[str, Any], remote_path: str, dest: Path) -> None:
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
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    response = await yandex_http.request(
        "GET", str(href), timeout=None, follow_redirects=True, write_to=partial
    )
    if response.status_code >= 300:
        partial.unlink(missing_ok=True)
        raise YandexDiskError(response.status_code, "download_failed")
    if not partial.is_file():
        partial.write_bytes(response.content)
    partial.replace(dest)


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
    _max_files, max_bytes = await sync_limits()
    for change in changes:
        relative = str(change.get("path") or "")
        remote = _remote_file(binding, relative)
        local_file = local_dir.joinpath(*Path(relative).parts)
        kind = str(change.get("type") or "")
        if kind == "deleted":
            try:
                await delete_path(binding, remote)
            except YandexDiskError as exc:
                if exc.status != 404:
                    raise
            continue
        if not local_file.is_file():
            continue
        payload = local_file.read_bytes()
        if max_bytes is not None and len(payload) > max_bytes:
            logger.info("yandex push skipped oversized path=%s", relative)
            continue
        await upload_bytes(binding, remote, payload)


def _safe_name(name: str) -> str:
    cleaned = Path(str(name or "")).name
    if not cleaned or cleaned in {".", ".."} or "/" in cleaned:
        return ""
    return cleaned


def _prune_local_extras(local_dir: Path, remote_files: set[str], *, now: float | None = None) -> int:
    """Remove local files the Disk no longer has.

    A file younger than ten minutes stays. That is the same grace Nextcloud
    uses so a note the agent just created is not deleted before it is uploaded.
    """
    moment = time.time() if now is None else now
    if not local_dir.is_dir():
        return 0
    deleted = 0
    for path in sorted((item for item in local_dir.rglob("*") if item.is_file()), reverse=True):
        if path.name.endswith(".part"):
            continue
        relative = path.relative_to(local_dir).as_posix()
        if relative in remote_files:
            continue
        if moment - path.stat().st_mtime < _LOCAL_GRACE_SECONDS:
            continue
        path.unlink()
        deleted += 1
        parent = path.parent
        while parent != local_dir and parent.exists():
            try:
                next(parent.iterdir())
                break
            except StopIteration:
                parent.rmdir()
                parent = parent.parent
    return deleted


async def _download_tree(
    binding: dict[str, Any],
    remote: str,
    local_dir: Path,
    state: dict[str, int],
    seen: set[str],
    remote_files: set[str],
) -> None:
    max_files, max_bytes = await sync_limits()
    stack: list[tuple[str, Path]] = [(normalize_disk_path(remote), local_dir)]
    while stack:
        current, folder = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        folder.mkdir(parents=True, exist_ok=True)
        for item in await list_dir(binding, current):
            name = _safe_name(str(item.get("name") or ""))
            if not name:
                state["skipped"] += 1
                continue
            if item.get("type") == "dir":
                child = normalize_disk_path(str(item.get("path") or f"{current}/{name}"))
                if child == current or child in seen:
                    continue
                stack.append((child, folder / name))
                continue
            relative = (folder / name).relative_to(local_dir).as_posix()
            remote_files.add(relative)
            size = int(item.get("size") or 0)
            if (max_files is not None and state["downloaded"] >= max_files) or (
                max_bytes is not None and size > max_bytes
            ):
                state["skipped"] += 1
                continue
            dest = folder / name
            if dest.is_file() and dest.stat().st_size == size:
                continue
            await download_to_path(binding, str(item.get("path") or ""), dest)
            state["downloaded"] += 1


async def sync_folder(binding: dict[str, Any], local_dir: Path) -> dict[str, Any]:
    """Download the chosen folder, including nested folders. The root may be the whole Disk."""
    meta = binding.get("meta") if isinstance(binding.get("meta"), dict) else {}
    if not meta.get("folder_chosen"):
        raise APIError("folder_required", "Сначала выберите папку на Яндекс.Диске")
    remote_root = normalize_disk_path(str(binding.get("remote_root") or "/"))
    state = {"downloaded": 0, "skipped": 0}
    remote_files: set[str] = set()
    await _download_tree(binding, remote_root, local_dir, state, set(), remote_files)
    deleted = _prune_local_extras(local_dir, remote_files)
    logger.info(
        "yandex sync binding_id=%s downloaded=%s skipped=%s deleted=%s",
        binding.get("id"),
        state["downloaded"],
        state["skipped"],
        deleted,
    )
    return {"downloaded": state["downloaded"], "skipped": state["skipped"], "deleted": deleted}
