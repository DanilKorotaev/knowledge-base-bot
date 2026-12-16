"""Storage binding rows: shape, public JSON, and the Nextcloud cache view.

Legacy ``users.kb_folder`` / ``users.nc_app_password_enc`` stay as a cache
until the union-workspaces cutover. ``local_subdir`` is empty while the
vault root itself is still the Nextcloud mirror.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROVIDER_NEXTCLOUD = "nextcloud"
LABEL_NEXTCLOUD = "Nextcloud"
LAYOUT_VAULT_ROOT = "vault-root"
META_VAULT_ROOT = json.dumps({"layout": LAYOUT_VAULT_ROOT}, separators=(",", ":"))

_BINDING_FIELDS = (
    "id",
    "user_id",
    "provider",
    "label",
    "remote_root",
    "local_subdir",
    "credentials_enc",
    "status",
    "meta",
    "created_at",
    "updated_at",
)


def binding_from_sequence(row: tuple[Any, ...] | list[Any]) -> dict[str, Any]:
    data = dict(zip(_BINDING_FIELDS, row))
    return normalize_binding_row(data)


def normalize_binding_row(row: dict[str, Any]) -> dict[str, Any]:
    meta = row.get("meta")
    if isinstance(meta, str):
        if not meta.strip():
            meta = {}
        else:
            try:
                meta = json.loads(meta)
            except json.JSONDecodeError:
                meta = {}
    elif meta is None:
        meta = {}
    out = dict(row)
    out["meta"] = meta if isinstance(meta, dict) else {}
    if not out.get("remote_root"):
        out["remote_root"] = "/"
    if out.get("local_subdir") is None:
        out["local_subdir"] = ""
    if not out.get("status"):
        out["status"] = "disabled"
    return out


def binding_from_user_cache(user: dict[str, Any]) -> dict[str, Any]:
    """Nextcloud binding view from the legacy user columns (pre-union)."""
    enc = user.get("nc_app_password_enc")
    active = bool(enc)
    return {
        "id": None,
        "user_id": user.get("id"),
        "provider": PROVIDER_NEXTCLOUD,
        "label": LABEL_NEXTCLOUD,
        "remote_root": user.get("kb_folder") or "/",
        "local_subdir": "",
        "credentials_enc": enc,
        "status": "active" if active else "disabled",
        "meta": {"layout": LAYOUT_VAULT_ROOT},
    }


def user_with_binding(user: dict[str, Any], binding: dict[str, Any]) -> dict[str, Any]:
    """Overlay binding credentials onto a user dict for NextCloudService.for_user."""
    merged = dict(user)
    merged["kb_folder"] = binding.get("remote_root") or "/"
    merged["nc_app_password_enc"] = binding.get("credentials_enc")
    return merged


def public_binding(row: dict[str, Any]) -> dict[str, Any]:
    """API shape. Never includes ``credentials_enc``."""
    normalized = normalize_binding_row(row)
    return {
        "id": normalized.get("id"),
        "provider": normalized.get("provider"),
        "label": normalized.get("label") or normalized.get("provider"),
        "remote_root": normalized.get("remote_root") or "/",
        "local_subdir": normalized.get("local_subdir") or "",
        "status": normalized.get("status") or "disabled",
        "has_credentials": bool(normalized.get("credentials_enc")),
        "meta": normalized.get("meta") or {},
    }


def local_root_for_binding(vault: Path, binding: dict[str, Any]) -> Path:
    """Vault path this binding mirrors. Empty ``local_subdir`` is the vault root."""
    raw = (binding.get("local_subdir") or "").strip().strip("/")
    if not raw or raw == ".":
        return vault
    parts = Path(raw).parts
    if ".." in parts:
        raise ValueError("local_subdir must stay inside the user vault")
    return vault.joinpath(*parts)
