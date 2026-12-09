"""Parse and apply kb-rich-v1 trailers from assistant replies (KB App channel)."""

from kb_app_api.rich_replies.apply import apply_rich_reply
from kb_app_api.rich_replies.parse import ParsedRichReply, parse_kb_rich_v1

__all__ = ["ParsedRichReply", "parse_kb_rich_v1", "apply_rich_reply"]
