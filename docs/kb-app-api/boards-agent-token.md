# Boards agent machine token

**Status:** 2026-12  
**Code:** `kb_app_api/deps.py` (`get_boards_api_user`), `config.KB_BOARDS_AGENT_TOKEN`

## Problem

After multi-user JWT, MCP cannot use the old shared Bearer. Putting an **App user password** in `.env` is the wrong trust model. A machine token that can `act-as` **any** login would let one agent create boards for other people — also wrong.

## Model

| Who | How boards are authorized |
|-----|---------------------------|
| Host / IDE agent on mini (owner) | `KB_BOARDS_AGENT_TOKEN` + **fixed** `KB_BOARDS_AGENT_DEFAULT_USER` (e.g. `danilpdr`) |
| Any App user (incl. other people) | **Their own** access JWT from login / in-app agent session |

Machine token rules:

- Accepted **only** on `/api/boards*` (this dependency).
- Always resolves to `KB_BOARDS_AGENT_DEFAULT_USER` only.
- Header `X-KB-Boards-For-User` may repeat that login; **another login → 403**.
- Same Bearer on `/api/auth/me`, sessions, admin → **401**.

So: other users cannot use the host token to write into your boards, and the host token cannot write into theirs. User B’s agent must run under **B’s JWT**.

## Ops

```bash
KB_BOARDS_AGENT_TOKEN=<urlsafe 32+>
KB_BOARDS_AGENT_DEFAULT_USER=danilpdr
# restart kb-app-api-host
```

Rotate the env value; no user password change.

## Later (optional)

Per-user boards agent tokens (like ingress) if headless multi-tenant agents need boards without a user JWT in MCP env. Until then: one bound host token + per-user JWTs.
