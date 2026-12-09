"""Register kb-rich artifacts as message attachments and optional structured_ui."""

from __future__ import annotations

import logging
import mimetypes
import uuid
from pathlib import Path
from typing import Any

from kb_app_api.rich_replies.parse import ParsedRichReply, RichArtifact
from kb_app_api.structured_ui.validate import StructuredUIValidationError, validate_screen_document

logger = logging.getLogger(__name__)

_IMAGE_ROLES = frozenset({"image", "photo"})
_VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm"}


def _sniff_image(data: bytes) -> bool:
    if len(data) >= 8 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if len(data) >= 3 and data[:3] == b"\xff\xd8\xff":
        return True
    if len(data) >= 6 and data[:6] in (b"GIF87a", b"GIF89a"):
        return True
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def _file_type_for_artifact(artifact: RichArtifact, path: Path, data: bytes) -> str:
    role = artifact.role
    if role in _IMAGE_ROLES or _sniff_image(data):
        return "photo"
    if role == "video" or path.suffix.lower() in _VIDEO_EXT:
        return "video"
    mime, _ = mimetypes.guess_type(path.name)
    if mime and mime.startswith("image/"):
        return "photo"
    if mime and mime.startswith("video/"):
        return "video"
    return "document"


def resolve_artifact_path(
    *,
    kb_root: Path,
    session_id: int,
    relative_path: str,
) -> Path:
    """
    Resolve artifact path under the user vault.

    Must stay inside ``.kb_app_api_uploads/{session_id}/`` (agent writes under
    ``…/agent/`` by convention).
    """
    raw = (relative_path or "").strip().lstrip("/")
    if not raw or ".." in Path(raw).parts:
        raise ValueError("artifact path invalid")
    root = kb_root.resolve()
    upload_root = (root / ".kb_app_api_uploads" / str(session_id)).resolve()
    candidate = (root / raw).resolve()
    try:
        candidate.relative_to(upload_root)
    except ValueError as exc:
        raise ValueError(
            f"artifact path must be under .kb_app_api_uploads/{session_id}/"
        ) from exc
    if not candidate.is_file():
        raise FileNotFoundError(f"artifact file missing: {raw}")
    return candidate


async def apply_rich_reply(
    *,
    db: Any,
    session_id: int,
    message_id: int,
    kb_root: Path,
    parsed: ParsedRichReply,
    apply_structured_ui: bool,
) -> dict[str, Any]:
    """
    Attach artifacts to the assistant message; optionally set structured_ui.

    Returns a small stats dict for logging/tests.
    """
    stats: dict[str, Any] = {
        "attachments": 0,
        "structured_ui": False,
        "errors": [],
    }
    if parsed.parse_error:
        stats["errors"].append(parsed.parse_error)
        logger.info(
            "kb-rich-v1 parse_error session=%s message=%s: %s",
            session_id,
            message_id,
            parsed.parse_error,
        )

    for artifact in parsed.artifacts:
        try:
            path = resolve_artifact_path(
                kb_root=kb_root,
                session_id=session_id,
                relative_path=artifact.path,
            )
            data = path.read_bytes()
            ftype = _file_type_for_artifact(artifact, path, data)
            file_name = artifact.file_name or path.name
            await db.add_attachment(
                session_id=session_id,
                message_id=message_id,
                file_type=ftype,
                file_id=f"kb_app_api:{uuid.uuid4().hex}",
                file_path=str(path),
                file_name=file_name,
                file_size=len(data),
            )
            stats["attachments"] += 1
        except Exception as exc:
            msg = f"{artifact.path}: {exc}"
            stats["errors"].append(msg)
            logger.warning(
                "kb-rich artifact skipped session=%s message=%s: %s",
                session_id,
                message_id,
                msg,
            )

    if apply_structured_ui and parsed.structured_ui is not None:
        try:
            document = validate_screen_document(parsed.structured_ui)
            await db.set_message_structured_ui(int(message_id), document)
            stats["structured_ui"] = True
        except (StructuredUIValidationError, Exception) as exc:
            msg = f"structured_ui: {exc}"
            stats["errors"].append(msg)
            logger.warning(
                "kb-rich structured_ui skipped session=%s message=%s: %s",
                session_id,
                message_id,
                msg,
            )

    return stats
