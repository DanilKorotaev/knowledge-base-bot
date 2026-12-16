# Storage bindings

Nextcloud stays the required disk. The user row is no longer the only place that fact lives.

## Model

`user_storage_bindings` — one row per user and provider.

| Field | Now |
|-------|-----|
| `provider` | `nextcloud` |
| `remote_root` | same value as `users.kb_folder` |
| `credentials_enc` | same Fernet blob as `users.nc_app_password_enc` |
| `local_subdir` | empty: the mirror is still the vault root (`users/<login>/`) |
| `status` | `active` when an app password is stored, otherwise `disabled` |
| `meta.layout` | `vault-root` until the union-workspaces move |

`users.kb_folder` and `users.nc_app_password_enc` are a cache. Creating an app user, saving the app password, and changing `kb_folder` upsert the Nextcloud row in the same write. Startup also backfills rows for users who already had a Nextcloud username or app password (`ON CONFLICT DO NOTHING`).

`SyncService.for_user` builds a `NextcloudAdapter` from that binding (or from the cache when the caller only has the user dict) and syncs through the wrapped `NextCloudService`. Behaviour for an existing user does not change: same vault directory, same WebDAV root.

## HTTP

Auth: Bearer access token.

`GET /api/storage/bindings`

```json
{
  "bindings": [
    {
      "id": 1,
      "provider": "nextcloud",
      "label": "Nextcloud",
      "remote_root": "/KnowledgeBase",
      "local_subdir": "",
      "status": "active",
      "has_credentials": true,
      "meta": {"layout": "vault-root"}
    }
  ]
}
```

`credentials_enc` is not in the response.

`GET /api/storage/providers`

```json
{"nextcloud": {"enabled": true}}
```

`enabled` is true when `NEXTCLOUD_URL` is set on the instance. It does not mean this user has finished connecting.

## Tests

`kb_app_api/tests/test_storage_bindings.py` — migration backfill, sync via the adapter, no secrets in JSON.
