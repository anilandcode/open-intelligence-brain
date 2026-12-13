# Oracle VM deployment (live home)

The live Brain runs on one Oracle Always Free A1 VM: Caddy terminates TLS for
`brain.trulyagentic.io` (console + API + `/mcp`) and `bridge.trulyagentic.io`
(the mcp-auth-bridge broker), and PostgreSQL 18 runs on the same box. Cloud Run
(`scripts/deploy-cloud-run.sh`) is the rollback path only.

These files are **templates of that shape**, written from the repository, not
copied from the VM. Reconcile them with what is actually running before relying
on them, then keep them in sync, so the box can be rebuilt from the repo.

| File | Goes to | Purpose |
|---|---|---|
| `Caddyfile` | `/etc/caddy/Caddyfile` | TLS + reverse proxy for both hostnames, security headers |
| `open-brain.service` | `/etc/systemd/system/` | Runs the image selected by `/etc/open-brain/release.env` |
| `brain.env.example` | `/etc/open-brain/brain.env` (mode 600) | Production settings, no secrets committed |
| `open-brain-backup.service` + `.timer` | `/etc/systemd/system/` | Nightly `scripts/backup-postgres.sh` |

## Network rules

Only 80 and 443 should be reachable from the internet. Port 22 should be limited
to your own address (or closed in favour of the OCI bastion). `scripts/oracle-brain-deploy.sh`
historically opened **8000** to `0.0.0.0/0`; remove that ingress rule from the
`brain-public-sl` security list. The app image uses host networking to reach
local PostgreSQL and Uvicorn listens on all interfaces; block direct inbound
access to 8080 in both OCI and VM firewalls. Keep the bridge, PostgreSQL (5432)
and engine (6767/6799) on loopback so Caddy is the only public entry point.

Check from outside the VM:

```bash
for p in 22 80 443 5432 6767 8000 8080; do nc -z -G 3 <vm-ip> $p && echo "$p open" || echo "$p closed"; done
```

## Versioned release and rollback

The **Oracle release** Actions workflow is manual-only and defaults to a
credential-free dry run. The same local check is:

```bash
bash deploy/oracle-vm/release.sh v2.4.0 --dry-run
```

Use `releases.tsv` to add reviewed release pins (version, exact repository
commit, expected distinct paths in `/openapi.json`, not HTTP methods). For this
milestone, `v2.4.0` selects the reviewed **main** snapshot with 100 paths and
reports `2.4.0`. The existing Git tag `v2.4.0` is an older commit with the same
package version; this flow does not move or deploy that tag.

**Anil: one-time setup before enabling a live run**

1. Reconcile the templates with the VM. Verify the existing systemd service,
   Docker container (both named `open-brain`), local health endpoints and
   OpenAPI baseline (expected `1.1.0` / 66 paths at `127.0.0.1:8080`). Keep the
   real env file, Caddy config, port and container flags; do not overwrite the
   service blindly with the template. Check that the runtime env has the
   existing PostgreSQL, identity, bridge and model provider settings (the image
   requires `PROXY_UPSTREAM` and `PROXY_API_KEY`).
2. As an administrator, create root-owned `/etc/open-brain/release.env` (mode
   600) containing exactly `BRAIN_RELEASE_IMAGE=<full sha256 image ID>`. Get
   the ID from `sudo docker inspect --type container --format '{{.Image}}' open-brain`.
   Update the reconciled service to use the template's `EnvironmentFile` and
   `${BRAIN_RELEASE_IMAGE}` image argument; run `sudo systemctl daemon-reload`.
   Install the reviewed VM helper with
   `sudo install -o root -g root -m 0755 deploy/oracle-vm/deploy-release.py /usr/local/sbin/open-brain-deploy`.
   The VM needs native ARM Docker with build access to base images and
   dependency downloads, Python 3 and space for the old and new images.
3. Set up a dedicated SSH account/key and allow noninteractive sudo for
   `/usr/local/sbin/open-brain-deploy` only. Treat this key as privileged: the
   helper builds trusted source as root via Docker. Keep SSH restricted to an
   approved runner network; if the GitHub-hosted runner cannot reach the VM
   under that policy, use a trusted runner with approved network access rather
   than opening SSH globally.
4. In GitHub, protect the `oracle-production` environment with required
   review and restrict it to `main`. Add secrets `ORACLE_SSH_TARGET` (`user@host`,
   default SSH port), `ORACLE_SSH_PRIVATE_KEY` (dedicated private key), and
   `ORACLE_SSH_KNOWN_HOSTS` (host key verified out of band). Set the environment
   variable `ORACLE_GOOGLE_CLIENT_ID` to the public client ID already configured
   in the VM. No app, database or OCI credentials are passed through Actions.

Before approving a live run, rehearse the upgrade **and the old image restart**
against a restored copy of the v1.1.0 database, then take a fresh off-VM
PostgreSQL backup and record the current image ID. Once ready, dispatch from
`main` with `dry_run` unchecked. The helper builds the pinned archive on the
VM before restarting the service, retains the old image as
`open-brain:rollback`, and switches by full image ID. It checks local
liveness, DB readiness, and the expected OpenAPI version and path count.
Failure restores the previous image and verifies the recorded baseline; the
workflow fails even when that recovery succeeds. These checks do not exercise
public TLS, DNS or OAuth; verify those separately after the approved deploy.

Rollback does **not** undo PostgreSQL changes made by startup or by users.
Do not prune the rollback image. If the old release does not work against the
upgraded database, stop writes and follow the database restore runbook with
the pre-deploy backup (reconcile any writes since the backup before restoring).

## Boot guards

With `BRAIN_PUBLIC_BASE_URL` set to an `https://` origin the app treats itself as
public: it refuses to start on the default owner token, never seeds demo data,
and only lets emails in `BRAIN_BOOTSTRAP_ALLOWED_EMAILS` claim the first-owner
role. It logs any legacy owner grant left by a previous owner token; set
`BRAIN_RETIRE_LEGACY_OWNER_GRANTS=true` for one boot to remove them.

## Restore drill

```bash
createdb brain_restore_check
pg_restore --no-owner --dbname=brain_restore_check /var/backups/open-brain/brain-<stamp>.dump
psql brain_restore_check -c 'select count(*) from knowledge;'
dropdb brain_restore_check
```
