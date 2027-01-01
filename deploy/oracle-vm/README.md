# Oracle VM deployment

The live host is an Oracle VM.Standard.E2.1.Micro: x86_64, Ubuntu 24.04, about
1 GB RAM, and no swap. Brain is a native checkout at `/home/ubuntu/brain`, not
Docker. The VM has system Python 3.12 and the API venv
`/home/ubuntu/brain/api/.venv`; Node/npm are not installed there. The frontend
is built by the release runner and installed at `/home/ubuntu/brain/web/dist`.
PostgreSQL 18 is the active cluster on port 5433 (`brain`); the PG16 cluster on
5432 is unused. Caddy routes `brain.trulyagentic.io` to `127.0.0.1:8000` and
`bridge.trulyagentic.io` to `127.0.0.1:8080`. The live baseline is 2.4.0 with
100 OpenAPI paths at `127.0.0.1:8000`.

| File | Install as | Purpose |
|---|---|---|
| `brain-api.service` | `/etc/systemd/system/brain-api.service` | Native API service |
| `brain-worker.service` | `/etc/systemd/system/brain-worker.service` | Native background worker |
| `Caddyfile` | `/etc/caddy/Caddyfile` | TLS, proxy and security headers |
| `brain.env.example` | `/home/ubuntu/.brain-env` (mode 600) | Production settings; fill in secrets locally |
| `open-brain-backup.service` + `.timer` | `/etc/systemd/system/` | Nightly PostgreSQL backup |

## Network rules

Allow inbound 80/443. Restrict SSH to an approved source address or bastion.
Keep 8000 (API), 8080 (bridge), and 5433 (PostgreSQL) private; PostgreSQL should
listen on localhost. Remove any historical rule opening 8000 to
`0.0.0.0/0`. Check the OCI security list and VM firewall, not just one layer:

```bash
for p in 22 80 443 5433 8000 8080; do
  nc -z -w3 <vm-ip> "$p" && echo "$p open" || echo "$p closed"
done
```

## Restricted deploy account

Create a password-locked system account with an interactive shell for SSH:

```bash
sudo useradd --system --create-home --home-dir /home/deploy --shell /bin/bash --user-group deploy
sudo passwd --lock deploy
sudo install -d -o deploy -g deploy -m 0700 /home/deploy/.ssh
```

Install the deploy public key as a single line prefixed by `restrict ` in
`/home/deploy/.ssh/authorized_keys`, owned by `deploy` and mode 600. For
example, the line shape is `restrict ssh-ed25519 <public-key> release-runner`.
Then install the root-owned helper and permit only that sudo command:

```bash
sudo install -o root -g root -m 0755 deploy/oracle-vm/deploy-release.py /usr/local/sbin/open-brain-deploy
sudo install -d -o root -g root -m 0700 /var/lib/open-brain-deploy
printf '%s\n' 'deploy ALL=(root) NOPASSWD: /usr/local/sbin/open-brain-deploy' |
  sudo tee /etc/sudoers.d/open-brain-deploy >/dev/null
sudo chmod 0440 /etc/sudoers.d/open-brain-deploy
sudo visudo -cf /etc/sudoers.d/open-brain-deploy
```

The root helper accepts a git bundle and prebuilt frontend, takes a PostgreSQL
backup under `/home/ubuntu/backups`, and switches the checkout and `web/dist`.
It checks both native services and the live/ready/OpenAPI endpoints before
reporting success. Its failure path restores the previous commit and frontend.

## GitHub release environment

The manual **Oracle release** workflow runs a dry-run by default; live deploys
are restricted to `main` and the protected `oracle-production` environment.
Configure these environment secrets and variable:

- `ORACLE_SSH_TARGET` secret, e.g. `deploy@129.158.45.154`
- `ORACLE_SSH_PRIVATE_KEY` secret for the restricted deploy key
- `ORACLE_SSH_KNOWN_HOSTS` secret with the verified host key
- `ORACLE_GOOGLE_CLIENT_ID` variable with the public Google OAuth client ID
- `ORACLE_SITE_URL` variable set to `https://open-brain-bice.vercel.app` for the
  live console's home link (optional when no external site link is wanted)

The runner builds with Node 24 and sends the bundle and `dist/` over
host-key-pinned SSH. It sets `VITE_GOOGLE_CLIENT_ID` and, when configured,
`VITE_SITE_URL` from `ORACLE_SITE_URL`, which must be an HTTPS origin without a
path or trailing slash. The production API URL defaults to
`window.location.origin`, correct for the same-origin console;
`VITE_SHOW_LANDING` remains false and `VITE_CONSOLE_URL` remains empty so
console navigation stays local. Never set `VITE_API_TOKEN`; tokens are runtime
credentials and must not be compiled into the frontend.

## Boot guards, backups and rollback

### Recovering from embedding startup pressure

If SSH is unresponsive, use the OCI serial console or rescue access. Stop
`brain-api` and `brain-worker` before retrying startup. In the existing
`/home/ubuntu/.brain-env`, set `BRAIN_EMBEDDING_PROVIDER=none` and
`BRAIN_EMBEDDING_BACKFILL_ON_STARTUP=false`, preserving ownership and mode.
The release helper does not update this file.

Start `brain-api` first and check `http://127.0.0.1:8000/health/live` and
`/health/ready`. Then start `brain-worker` and check public HTTPS. This
restores keyword retrieval without deleting stored embeddings.

If the API is still down, the release helper cannot roll back a failed
baseline probe. With both Brain services stopped, restore the last known-good
commit and its matching frontend from `web/dist.rollback` (if verified to
match) or a trusted release artifact. Reinstall its API with
`/home/ubuntu/brain/api/.venv/bin/python -m pip install -e /home/ubuntu/brain/api`
as `ubuntu`, then repeat the health checks. For v2.20.0, v2.19.2 is pinned in
`releases.tsv`. Do not restore the database unless the prior release is
incompatible and writes since the backup have been accounted for.

### Configuration and backups

Keep `/home/ubuntu/.brain-env` mode 600 and owned by `ubuntu`; it contains
database, identity, bridge and owner credentials and must not be committed.
If no `BRAIN_VAULT_KEY`, `BRAIN_VAULT_KEYS` or OCI KMS key is configured, the
API and worker create `/home/ubuntu/.brain-vault-key` with mode 600 and use it
to encrypt saved connections. `BRAIN_VAULT_KEY` still takes precedence over the
file. Back up the file securely to a location separate from the database
backups (`/home/ubuntu/backups` and `/var/backups/open-brain`); losing it makes
saved provider connections unreadable. Deploy cleanup is confined to
`/home/ubuntu/brain`, so the default key file survives releases.
With `BRAIN_PUBLIC_BASE_URL=https://brain.trulyagentic.io`, the app refuses the
default owner token and demo seeding. Only addresses in
`BRAIN_BOOTSTRAP_ALLOWED_EMAILS` can claim the first-owner role on a public
deployment. Legacy owner grants are logged at boot; set
`BRAIN_RETIRE_LEGACY_OWNER_GRANTS=true` for one boot to remove them after
rotating `BRAIN_OWNER_TOKEN`, then set it back to false. Generate the owner
token with `openssl rand -hex 32`; keep `BRAIN_SEED_DEMO=false`.

The nightly backup service runs as `postgres` and writes to
`/var/backups/open-brain`, since the `postgres` user cannot be assumed to write
inside `/home/ubuntu/backups`. Create its directory once with
`sudo install -d -o postgres -g postgres -m 0750 /var/backups/open-brain`. The
deploy helper's pre-deploy dump is separate and stored in
`/home/ubuntu/backups`.

The reviewed release manifest currently pins v2.20.0 to the release snapshot with
196 paths. Validate it locally without SSH:

```bash
bash deploy/oracle-vm/release.sh v2.20.0 --dry-run
```

Before approving a live deploy, rehearse the upgrade and prior-release restart
against a restored copy of the database, then take and verify an off-VM backup.
The helper's readiness checks do not exercise public TLS, DNS or OAuth; check
those separately after an approved deploy.

Rollback **does not undo database migrations or user writes**. If the previous
release cannot run against the upgraded schema, stop writes and use the
pre-deploy backup after accounting for writes since that backup. A restore
drill against PostgreSQL 18 is:

```bash
createdb -p 5433 brain_restore_check
pg_restore -p 5433 --no-owner --dbname=brain_restore_check /var/backups/open-brain/brain-<stamp>.dump
psql -p 5433 brain_restore_check -c 'select count(*) from knowledge;'
dropdb -p 5433 brain_restore_check
```
