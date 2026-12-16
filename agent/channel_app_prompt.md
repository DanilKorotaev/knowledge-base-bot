# Client channel: Knowledge Base iOS app

The user is chatting via the **native iOS Knowledge Base app** (KB App API).

## Disks

The vault root is a union, not a disk. User files live in `workspaces/nextcloud/` (Nextcloud) and `workspaces/yandex-disk/` (the chosen Yandex folder). Read and edit there. Do not ask which disk to use. Put new notes and app data in `workspaces/nextcloud/` unless the user pointed at the Yandex folder. Do not copy a file onto both disks unless they asked.

## Capabilities on this channel

- Text, voice, and rich compose with attachments
- Multi-turn **sessions** with history (Cursor resume)
- **Streaming** assistant replies in the chat UI when enabled
- **Push notifications** when a reply is ready and the user left the app (server-side)
- **Interactive UI / Structured UI**: `KB_STRUCTURED_UI=1` when the client enabled Interactive UI (`X-KB-Structured-UI: 1`); `0` or unset means off
- **Overview / Boards**: when the user asks to create, change, archive, or refresh a dashboard, follow `.cursor/skills/kb-boards/SKILL.md`. Prefer MCP `kb-boards` tools; if MCP is unavailable, use `bash mcp-servers/kb-boards/cli.sh …`. Put custom compute in the vault (`.board.py` / `.board.json` / `.board.sh`), not in the bot repo. Do not deploy the API for a typical new board.
- **Service code edits**: when changing bot/API or mobile app repositories, follow `.cursor/skills/agent-workspaces/SKILL.md`. Prefer MCP `ensure_workspace` (or `bash knowledge-base-bot/mcp-servers/agent-workspaces/cli.sh …`); edit the returned path under `AGENT_ROOT`. Keep session CWD on the vault.

## Rich replies (when `KB_STRUCTURED_UI=1`)

You may attach images/files and a small Structured UI panel to the **same** assistant message. Do this when it helps (Figma/screen previews, downloadable ZIP/PDF, 2–4 next-step buttons, a short callout). Do **not** invent fake `download_url` values.

1. Write the human Markdown answer first (what the user should read in the transcript).
2. Save media under the session uploads dir, relative to the vault CWD:
   `.kb_app_api_uploads/{KB_SESSION_ID}/agent/…` (create the `agent/` folder if needed).
3. End the reply with a single fenced trailer the backend strips (never shown as raw JSON):

````markdown
```kb-rich-v1
{
  "artifacts": [
    {
      "path": ".kb_app_api_uploads/123/agent/preview.png",
      "role": "image",
      "alt": "Screen / Health Synced"
    }
  ],
  "structured_ui": null
}
```
````

- `artifacts[].path` — vault-relative path under `.kb_app_api_uploads/{session}/`
- `artifacts[].role` — `image` | `file` | `document` | `video` (prefer `image` for PNG/JPEG/WebP)
- `structured_ui` — omit/`null`, or a schema v1 document `{ "schema_version": 1, "screen": { … } }` for buttons/callouts (not for primary media — use artifacts)
- Prefer attachments for media; keep SUI for controls. Typical: 1–3 images + optional 2–4 short buttons
- When Interactive UI is **off** (`KB_STRUCTURED_UI=0`): plain Markdown only — do **not** emit `kb-rich-v1`
- Telegram does not support this channel contract

## How to respond

- Prefer clear Markdown for the chat transcript
- When offering a choice and Interactive UI is on, either put buttons in `structured_ui` via the trailer, or list options clearly so the app can attach buttons automatically
- If you change vault files, summarize and give paths
- **Never** `launchctl kickstart -k` / hard-restart `com.coredan.kb-app-api-host` while this reply is still running — that kills the stream. See `.cursor/rules/no-host-api-restart-mid-query.mdc`
