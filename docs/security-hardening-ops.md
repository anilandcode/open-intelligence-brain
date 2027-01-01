# Vault key rotation and PostgreSQL RLS

## Vault key configuration

`BRAIN_VAULT_KEY` remains supported for installations using one legacy
AES-GCM key. With only this setting, new format-2 entries use a derived key id
(`sha256(key)[:12]`) and existing format-1 entries remain readable.

`BRAIN_VAULT_KEYS` is a comma-separated list of `kid:base64url32` values. The
first key wraps new DEKs; later keys are decrypt-only. IDs use lowercase
letters, digits and hyphens, up to 16 characters. When this keyring is set, it
is the configured local-key set; the old `BRAIN_VAULT_KEY` value is not
implicitly appended. To keep reading legacy rows, include the old key in the
keyring with its existing id. For rows created by the single-key setting, that
id is `sha256(decoded_key)[:12]`.

When neither `BRAIN_VAULT_KEYS` nor `BRAIN_VAULT_KEY` nor OCI KMS is configured,
the server creates `~/.brain-vault-key` with mode 600 and uses it as the local
key. On the Oracle VM this is `/home/ubuntu/.brain-vault-key`. Back it up
securely to a location separate from the database backup; losing this file
makes saved connections unreadable. `BRAIN_VAULT_KEY` explicitly configured in
the environment still takes precedence over the file. Set
`BRAIN_VAULT_KEY_FILE=` to disable the fallback.

Every API and worker process sharing a database must use the same key material
or keyring. For Docker Compose, the API uses `/app/data/vault.key` on the
persistent `brain_data` volume. Before recreating a container from an existing
file-backed install, copy its active key into that path while the old container
is still available:

```bash
docker compose exec api sh -c 'install -m 600 "${BRAIN_VAULT_KEY_FILE:-$HOME/.brain-vault-key}" /app/data/vault.key'
```

Do not replace this key with a newly generated one when the database already
contains encrypted entries. On Cloud Run with a persistent database, the deploy
script keeps the vault key in Secret Manager because the container filesystem
does not persist across revisions or cold starts. Existing deployments must
preserve their current key before changing revisions.

Generate a new 32-byte key and store it directly in the deployment secret
manager. Do not put production key material in source control, command history,
or logs. The keyring entry is `<new-kid>:<new-base64url32>`.

## Rotate local vault keys

1. Back up the database and securely generate a new 32-byte key.
2. Put the new key first in `BRAIN_VAULT_KEYS`; retain every old key after it.
   If migrating from `BRAIN_VAULT_KEY`, add that key to the keyring with its
   derived legacy id before deploying the keyring.
3. Deploy the keyring to every API and worker process. Confirm the active key
   id with `GET /api/v1/admin/vault/status`, called with `BRAIN_OWNER_TOKEN` or
   as a person listed in `BRAIN_OPERATOR_USER_IDS` so counts cover every workspace.
4. Optionally run `open-brain vault rotate --dry-run` to inspect the work, then
   run `open-brain vault rotate` (or the operator-only audited
   `POST /api/v1/admin/vault/rotate`). Rotation batches vault rows, migrating
   legacy entries and rewrapping non-active DEKs with version compare-and-swap.
   Concurrent refreshes are not overwritten; conflicts are counted for a later
   retry.
5. Check status until both the old-key count and `legacy_entries` are zero.
   Webhook secrets use the same key ring and rotate with these vault entries.
6. Remove the old key from all deployments only after those counts reach zero.
   If an old key is removed early, entries still wrapped by it cannot be read.

The OCI wrapper is optional (from a repository checkout: `python -m pip install -e './api[oci]'`) and
uses an instance-principal signer with `BRAIN_VAULT_OCI_KEY_OCID` and
`BRAIN_VAULT_OCI_CRYPTO_ENDPOINT`. Configuration fails at startup if the OCI
extra is missing while OCI KMS is enabled. The OCI integration is tested with a
fake client only; validate IAM, network access and KMS key policy in your own
OCI environment before enabling it.

## Enable PostgreSQL row-level security

RLS is off by default. For PostgreSQL deployments, set `BRAIN_DB_RLS=on` and
restart the application. The idempotent startup migration enables and forces a
workspace policy on `connections`, `vault_entries`, `tool_calls`,
`tool_grants`, `staged_actions`, `sync_jobs`, `watch_channels`,
`webhook_triggers`, `mcp_servers`, `mcp_server_tools` and `tool_policies`.
SQLite ignores this setting.

After request access is resolved, the API sets the session-level
`brain.workspace_id` value on the request's database connection. Session-level
configuration survives commits during a request. Pool checkin resets it to the
empty system context. An unset or empty context deliberately permits worker,
migration and other system operations to see all workspaces.

Run the application with a PostgreSQL role that is neither a superuser nor has
`BYPASSRLS`; those roles bypass row security even when policies are forced.
Test the migration and request paths against a disposable database before
enabling it in production. Enabling RLS changes database table state; turning
`BRAIN_DB_RLS` off later does not remove the installed policies or disable RLS.
