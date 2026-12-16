# Admin users

**Code:** `routes/admin_users.py`  
**Auth:** `require_admin` (JWT user with `role=admin`)

## Endpoints

Prefix: `/api/admin/users`.

| Method | Path | Notes |
|--------|------|--------|
| GET | `/api/admin/users` | List |
| POST | `/api/admin/users` | Create (`login`, `role`, optional `cursor_isolation`, …) — may provision NC |
| PATCH | `/api/admin/users/{user_id}` | Patch role / isolation / flags |
| POST | `/api/admin/users/{user_id}/reset-password` | Issue temporary password |

Public user fields include `cursor_isolation`, `vault_root_relative`, role, etc. (no password hashes).

Default isolation for creates: `KB_APP_DEFAULT_CURSOR_ISOLATION` unless body overrides (`strict` \| `host`).

## Storage provider: Yandex Disk

`GET` / `PUT /api/admin/storage/providers/yandex_disk` stores the instance OAuth client. The secret is encrypted at rest and is not returned. Users only see `yandex_disk.enabled` on `GET /api/storage/providers`. Details: [storage-bindings.md](storage-bindings.md).

## Admin web

If `admin-web/` is present, FastAPI mounts static UI at `/admin/` (`main.py`). The same page has a Yandex Disk card: client id, secret, redirect URI, and the enable switch. The secret field stays empty after save; a blank secret does not replace the stored one.

Broader admin REST / web epic: [task-api-admin-rest-and-web.md](../tasks/pending/task-api-admin-rest-and-web.md).

## Tests

- `kb_app_api/tests/test_admin_users.py`
