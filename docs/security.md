# Security baseline

Assets, actors and trust boundaries are in the [threat model](threat-model.md).

This is a personal-first demo with a deliberate path to stronger isolation. It is not yet an internet-facing multi-tenant service.

## Implemented

- Every application endpoint checks `X-Brain-Token`.
- CORS accepts only configured origins.
- Input lengths, enumerated kinds, and sensitivity values are validated server-side.
- No HTML from source content is injected into the UI.
- No arbitrary shell, browser, SQL, or filesystem tool is exposed. The optional
  `brain_shell` interprets a fixed command set over database records and cannot
  access the host shell or filesystem. It requires `brain:read`; the raw-source
  subtree additionally requires `sources:read`. The caller's workspace and
  sensitivity ceiling apply to the entire view.
- No hosted-model call or telemetry is performed.
- Secrets, local databases, and exports are excluded from Git.
- Approval and rejection events are audited.
- Source versions and source spans are immutable and SHA-256 addressed.
- Knowledge revisions are append-only; supersession is an explicit owner action.
- Restore refuses to overwrite a non-empty workspace, and both restore endpoints require an owner or admin.
- Transfer (import of another workspace's backup) requires an owner or admin, an empty target, and the source workspace id typed back. It never carries or creates grants, API keys, members, sessions or audit actor ids.
- Empty-workspace checks ignore only `token.*` access-management audit actions; those audit rows remain in place after restore or transfer. Any other audit event still makes a target non-empty.
- Source deletion is preview-only and reports blocking canonical dependencies.
- The SPA static fallback containment-checks every resolved path inside `web/dist`; encoded traversal (`%2f`) cannot reach files outside it.
- Every boundary above is pinned by a regression test in `api/tests/test_security_regressions.py`, each proven to fail when its fix is reverted.
- Each hashed API credential may set a `public`, `internal`, or `private` sensitivity ceiling. It intersects the role ceiling and can only reduce access. The ceiling applies across collections, direct reads, search, chat, MCP, exports, and activity; `null` preserves the role default.
- Credentials whose effective permitted scope excludes private cannot list, read, or continue Studio interviews, drafts or harness turns; role-based access for members without a ceiling is unchanged.
- Studio mutations require `sources:write`; credentials whose effective ceiling cannot reopen private Studio records are refused, while unrestricted owner and member grants retain their access.
- Auto-approval is disabled when the read scope used for conflict and deduplication checks cannot inspect all sensitivity levels.
- MCP over HTTP binds every tool to the resolved caller's workspace and role; a member token reads as a member, and a token granted only to another workspace cannot read the default one.
- Token listings return a non-recoverable preview; a raw token string is shown exactly once, in the creation response.
- OAuth access, refresh, pending, and authorization-code rows stay bound to their originating API credential and inherit its read ceiling. Revoking a key deletes its linked OAuth rows in the same transaction; verification and refresh also reject missing, expired, or revoked credentials.
- `UsageEvent.actor` stores only a safe credential preview, `"owner"`, a user id, or `"local-mcp"`. Owner/admin `GET /api/v1/agents/activity` is workspace-scoped, ceiling-filtered, and joins statements through readable knowledge; query text is returned only when the effective permitted scope includes private.
- API-key minting cannot exceed the caller's role, effective sensitivity ceiling, or explicit operation scopes; omitted sensitivity ceilings inherit the caller's explicit ceiling.
- Outbound URLs (Jev evaluation) come from server configuration only — no endpoint accepts a caller-supplied destination URL.
- Agent access ceilings, OAuth links and revocation, and activity visibility are covered by regression tests in `api/tests/test_agent_access.py`.
- Role-preserving access to Studio records and harness turns is covered by regression tests in `api/tests/test_studio.py` and `api/tests/test_turns_api.py`.
- Scratch notes require at least internal sensitivity; public-only credentials cannot write them.
- Creating a workspace never stores a public identifier as a grant: a signed-in person becomes an owner member, an API key receives a new hashed owner key (returned once as `owner_token`), and only the bootstrap token gets a plaintext grant. The legacy grant lookup refuses `brn_`/`usr_` values, and boot deletes any such grant left from earlier versions.

## Known gaps (deliberate, documented)

- **Hashed API credentials enforce scopes.** New machine keys are
  `brn_live_…` secrets stored only as SHA-256 digests in `api_credentials`,
  with optional rows in `api_credential_scopes`. `require_scope` gates write
  and admin routes. Legacy free-form `workspace_grants.scope` is still
  listed but not operation-enforced; the bootstrap owner token remains a
  plaintext principal for emergency unlock during the v1.1 transition.
- **Human sign-in** (`user_sessions`, `sessions.py`, `auth_api.py`) supports
  `local` (dev claims) and `firebase` (ID token verification via optional
  `google-auth`). The provider boundary is real and tested — a credential is
  verified before any row is written, and one uninformative error covers every
  failure so it cannot be used to enumerate people. Session secrets are stored
  only as a SHA-256 hash; the raw value appears exactly once, in the login
  response. The web gate shows human sign-in when `/api/v1/auth/status`
  reports a provider; machine token paste always remains available.
- **A `User` is not a credential and a token is not a person.** `X-Brain-Token`
  carries only machine tokens; `X-Brain-Session` carries human sessions. A user
  id, provider subject, or email is rejected as a token. That separation is
  pinned by tests and must not be collapsed for convenience.
- **Audit events name a caller without storing credentials.** `actor_kind` is
  `user` / `token` / `system`; a token is recorded only as a non-recoverable
  preview. Tests assert the raw token appears in no audit column. Rows written
  before attribution existed resolve to `system`, never a fabricated person.
- The owner token is a long-lived static bearer credential (bootstrap only).
- SQLite/Postgres access control is application-level only; there is no
  row-level security in the database.
- **Still open for hosted Google UX:** Firebase web SDK button + first-owner
  membership bootstrap so a fresh Google account can be invited/joined without
  a prior `workspace_members` row.

Proven fixed in v1.0.2 (search persistence, not auth, but it is a safety property):
a contentless FTS5 index made `search_knowledge` return empty on every restart,
so the Brain abstained on its own approved knowledge. Three independent guards
now prevent a silent false abstention (content-storing FTS5 DDL, NULL-id
filtering, ILIKE fall-through when ranked ids resolve to nothing), with a
restart release gate on both dialects.

## Before remote deployment

- Replace the long-lived owner token with a hosted identity provider (Google/Firebase) behind the existing `IdentityProvider` protocol; short-lived sessions already exist for humans.
- Retire the legacy free-form `workspace_grants.scope` path and bootstrap token after the v1.1 transition; hashed credential scopes and sensitivity ceilings are enforced.
- Enforce TLS, strict host/origin policy, rate limits, and secure headers.
- Add workspace-scoped grants and PostgreSQL row-level security as defense in depth.
- Store original uploaded files outside the database with malware-safe parsing.
- Add payload-hash-bound action approvals.
- Encrypt backup archives and implement reviewed deletion propagation.
- Add SSRF protections before URL import and isolated parsers before PDFs/archives.
- Add dependency scanning, image pinning, an SBOM, and secret scanning in CI.
- Conduct prompt-injection, cross-workspace, and data-egress tests.

## Agent integrations

MCP exposes read tools under the same workspace, role, and per-credential sensitivity ceilings as the API. Agent reads are attributed without storing raw credentials. Proposal tools remain proposal-only; approval, policy changes, deletion, publication, and unrestricted execution stay unavailable to ordinary agent tokens.

Hosted Code Mode is off by default. When enabled, each run uses a fresh QuickJS
context without filesystem, process, environment, or direct network APIs. Its
only host interface is the scoped Brain bridge: provider grants and tool policy
still apply, and only humans can approve staged actions. Provider screening
flags and the untrusted warning follow the final result even after filtering.

Defaults per run: 16 KiB JavaScript, a 15-second request deadline, 64 MiB of
QuickJS memory, 20 read calls, five staged-write attempts, and 24 KiB of JSON
output. Two runs may be active per credential per process. An already-started
provider operation may still finish under its existing timeout after the MCP
request times out; the worker retains its concurrency slot until it stops.
Existing staged actions are not rolled back. Audit entries record the actor,
credential ID, attempted provider tool names, staged action IDs, duration,
and truncation/error status, not the submitted code or tool arguments.
