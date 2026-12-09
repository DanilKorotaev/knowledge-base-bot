# Rich replies (`kb-rich-v1`)

**Code:** `kb_app_api/rich_replies/`, wired from `services/query_processing_service.py`  
**Channel:** KB App only (`channel_app_prompt.md`). Telegram unchanged.

## Contract

Assistant Markdown may end with a fenced trailer the backend **strips** before saving `messages.content`:

````markdown
Human-readable answer…

```kb-rich-v1
{
  "artifacts": [
    {
      "path": ".kb_app_api_uploads/{session_id}/agent/preview.png",
      "role": "image",
      "alt": "optional"
    }
  ],
  "structured_ui": null
}
```
````

| Field | Meaning |
|-------|---------|
| `artifacts[].path` | Vault-relative path under `.kb_app_api_uploads/{session_id}/` |
| `artifacts[].role` | `image` \| `file` \| `document` \| `video` (`photo` → `image`) |
| `structured_ui` | `null` or schema v1 `{ "schema_version": 1, "screen": … }` |

## Pipeline

1. `KB_STRUCTURED_UI` is set `1`/`0` from Interactive UI (`X-KB-Structured-UI` / `allow_structured_ui`).
2. Parse + strip trailer always (so JSON never stays in the bubble).
3. If Interactive UI **on**: register artifacts via `add_attachment`; optionally `set_message_structured_ui`.
4. If Interactive UI **off**: strip only — no attachments / SUI from trailer.
5. Legacy `reply_suggest` runs only when Interactive UI is on **and** there was no trailer.

## Tests

- `kb_app_api/tests/test_rich_replies.py`
