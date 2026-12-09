"""Extract ``kb-rich-v1`` fenced JSON from an assistant Markdown reply."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

_TRAILER_OPEN_RE = re.compile(
    r"\n*[ \t]*```kb-rich-v1[ \t]*\r?\n",
    re.IGNORECASE,
)

_ALLOWED_ROLES = frozenset({"image", "photo", "file", "document", "video"})


@dataclass
class RichArtifact:
    path: str
    role: str = "image"
    alt: str | None = None
    file_name: str | None = None


@dataclass
class ParsedRichReply:
    content: str
    artifacts: list[RichArtifact] = field(default_factory=list)
    structured_ui: dict[str, Any] | None = None
    had_trailer: bool = False
    parse_error: str | None = None


def _normalize_structured_ui(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("structured_ui must be an object or null")
    if raw.get("schema_version") is not None and "screen" in raw:
        return raw
    # Allow { "screen": { "type": "vstack", ... } } without schema_version wrapper
    inner = raw.get("screen")
    if isinstance(inner, dict) and inner.get("type"):
        if "schema_version" in raw:
            return raw
        return {"schema_version": 1, "screen": inner}
    if raw.get("type") in (
        "vstack",
        "hstack",
        "text",
        "markdown",
        "button",
        "callout",
        "image",
        "file",
    ):
        return {"schema_version": 1, "screen": raw}
    raise ValueError("structured_ui missing schema_version/screen")


def _parse_artifacts(raw: Any) -> list[RichArtifact]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("artifacts must be an array")
    out: list[RichArtifact] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"artifacts[{index}] must be an object")
        path = str(item.get("path") or "").strip()
        if not path:
            raise ValueError(f"artifacts[{index}].path is required")
        role = str(item.get("role") or "image").strip().lower() or "image"
        if role not in _ALLOWED_ROLES:
            raise ValueError(f"artifacts[{index}].role unsupported: {role}")
        if role == "photo":
            role = "image"
        alt = item.get("alt")
        file_name = item.get("file_name") or item.get("filename")
        out.append(
            RichArtifact(
                path=path,
                role=role,
                alt=str(alt).strip() if alt is not None and str(alt).strip() else None,
                file_name=(
                    str(file_name).strip()
                    if file_name is not None and str(file_name).strip()
                    else None
                ),
            )
        )
    return out


def parse_kb_rich_v1(reply: str) -> ParsedRichReply:
    """
    Split human Markdown from an optional trailing `` ```kb-rich-v1 `` JSON fence.

    Always returns ``content`` safe to store/show (trailer removed when present).
    Invalid JSON / schema → content still stripped of the fence; ``parse_error`` set.
    """
    text = reply or ""
    opens = list(_TRAILER_OPEN_RE.finditer(text))
    if not opens:
        return ParsedRichReply(content=text)

    open_match = opens[-1]
    after = text[open_match.end() :]
    # Prefer a proper closing fence; tolerate glued follow-up text (concatenated
    # assistant turns) by stripping the fence and keeping the remainder.
    close = re.search(r"\r?\n?[ \t]*```[ \t]*", after)
    remainder = ""
    if close:
        body = after[: close.start()].strip()
        remainder = after[close.end() :]
    else:
        # Truncated trailer: take remainder; drop a dangling closing fence if present.
        body = after.strip()
        if body.endswith("```"):
            body = body[: -3].rstrip()

    content = text[: open_match.start()].rstrip()
    if remainder.strip():
        content = (content + "\n\n" + remainder.strip()).strip()
    try:
        payload = json.loads(body) if body else None
    except json.JSONDecodeError as exc:
        return ParsedRichReply(
            content=content,
            had_trailer=True,
            parse_error=f"invalid JSON: {exc}",
        )
    if not isinstance(payload, dict):
        return ParsedRichReply(
            content=content,
            had_trailer=True,
            parse_error="trailer root must be an object",
        )

    try:
        artifacts = _parse_artifacts(payload.get("artifacts"))
        structured_ui = _normalize_structured_ui(payload.get("structured_ui"))
    except ValueError as exc:
        return ParsedRichReply(
            content=content,
            had_trailer=True,
            parse_error=str(exc),
        )

    return ParsedRichReply(
        content=content,
        artifacts=artifacts,
        structured_ui=structured_ui,
        had_trailer=True,
    )
