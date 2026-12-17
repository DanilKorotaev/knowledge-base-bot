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
{"nextcloud": {"enabled": true}, "yandex_disk": {"enabled": false}}
```

`nextcloud.enabled` is true when `NEXTCLOUD_URL` is set on the instance. It does not mean this user has finished connecting.

`yandex_disk.enabled` is false until an admin stores the OAuth client and turns the provider on. The user payload has no client id and no secret.

## Admin: Yandex Disk OAuth

Auth: admin JWT.

`GET /api/admin/storage/providers/yandex_disk`

`PUT /api/admin/storage/providers/yandex_disk`

```json
{
  "enabled": true,
  "client_id": "…",
  "client_secret": "…",
  "redirect_uri": "https://kbapp.staging.coredan.ru/api/storage/bindings/yandex/oauth/callback"
}
```

`client_secret` is optional on a later PUT: omit it to keep the stored secret. The secret is Fernet-encrypted in `app_settings` (`storage.yandex_disk`) with the same key as Nextcloud app passwords. GET returns `client_secret_set`, never the secret or the ciphertext.

Turning the provider on requires client id, secret, and an https redirect (http is only accepted for localhost).

`POST /api/storage/bindings/yandex/oauth/start` returns `503 yandex_disk_disabled` while that switch is off. When it is on, the response is `{ "authorize_url", "state" }`. Yandex redirects the browser to `GET /api/storage/bindings/yandex/oauth/callback`, which stores the encrypted tokens and sends the user to `/app/?yandex=connected`. The web app opens Settings from that flag. `POST` on the same path is the same exchange for a client that already has the code. Tokens are not in either response.

`GET /api/storage/bindings/{id}/folders?path=` lists child folders. `PATCH` sets `remote_root`, including `/` for the whole Disk. `POST …/folders` creates one folder (`name`, `parent`, `select` defaults to true and makes that folder the chosen root). A name with `/` or `..` is rejected. A folder that already exists is `409 folder_exists`. `DELETE …/bindings/{id}?delete_local=false` removes the binding and its tokens. `delete_local=true` also removes only `workspaces/yandex-disk` inside that user's vault. Nothing on the Disk is deleted. `POST …/sync` downloads the chosen location, nested folders included, into `workspaces/yandex-disk/`, and removes local files the Disk no longer has. A local file younger than ten minutes is kept, the same grace as Nextcloud. A deleted change under `workspaces/yandex-disk/` is deleted on the Disk. Admin `max_files` and `max_bytes` are optional caps; empty means unlimited.

The button is in the web app Settings at `/app/`. iOS uses the same API later.

The agent cwd stays the user vault. After the one-time union move, Nextcloud files live in `workspaces/nextcloud/` and the chosen Yandex folder in `workspaces/yandex-disk/`. A change syncs only to the disk whose folder matches the path. Chat uploads (`.kb_app_api_uploads`) stay at the vault root. Conflicts stay last-write-wins, the same as Nextcloud sync today.

## Tests

`kb_app_api/tests/test_storage_bindings.py` — migration backfill, sync via the adapter, no secrets in JSON.

`kb_app_api/tests/test_storage_provider_settings.py` — Yandex stays off until admin settings exist; the secret is masked and is not logged.

`kb_app_api/tests/test_yandex_oauth.py` — code exchange, folder choice (including the disk root), and a download, with the Disk API mocked.
