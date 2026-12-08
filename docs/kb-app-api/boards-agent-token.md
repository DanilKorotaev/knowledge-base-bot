# Boards agent machine token

**Status:** 2026-12  
**Code:** `kb_app_api/deps.py` (`get_boards_api_user`), `config.KB_BOARDS_AGENT_TOKEN`

## Problem

After multi-user JWT, MCP cannot use the old shared `KB_APP_API_TOKEN` Bearer. Putting the **user password** in `.env` for boards is the wrong trust model.

## Model

One **host machine** secret:

| Env | Role |
|-----|------|
| `KB_BOARDS_AGENT_TOKEN` | Bearer accepted **only** on `/api/boards*` |
| `KB_BOARDS_AGENT_DEFAULT_USER` | App login to act as when header omitted |
| Header `X-KB-Boards-For-User` | Override target login per request |

- Constant-time compare of the agent token.
- Resolves the target App user + vault; boards stay **per-user** in DB.
- Same Bearer on `/api/auth/me`, sessions, admin → **401** (not a full user session).
- MCP `kb-boards` uses this token from host `.env` (never chat / `mcp.json`).

## Ops

```bash
# once on mini / MacBook host .env
KB_BOARDS_AGENT_TOKEN=<urlsafe 32+>
KB_BOARDS_AGENT_DEFAULT_USER=danilpdr
# restart kb-app-api-host
```

Rotate by regenerating the env value; no user password change.
