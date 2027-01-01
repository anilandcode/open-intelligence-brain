# Changelog

## Unreleased

- **Breaking for Brain-format webhook senders**: `X-Brain-Signature` now signs `{timestamp}.{delivery_id}.{body}` so a captured request cannot be replayed under a new `X-Brain-Delivery`. GitHub-format deliveries are also deduplicated by body hash.
- Fix Google sign-in replay: the server issues a single-use nonce for each redirect, and login refuses a Google ID token whose `nonce` claim is missing, different, reused, or was never issued. Pasting a Google ID token on the sign-in gate is no longer offered.

## [2.20.1] - 2027-01-01

- Make local CPU embeddings and startup embedding backfill opt-in to prevent out-of-memory failures on small Oracle VMs (#153).

## [2.20.0] - 2026-12-31

- Add local CPU semantic embeddings for paraphrase recall without model credentials (#136).
- Answer compound `ask_brain` questions when approved evidence supports each clause (#137).
- Keep concrete career preferences in owner profiles while filtering generic advice and prompts (#138).

## [2.19.2] - 2026-12-31

- Fix MCP scope gates and tool error messages, and return consistent list wrappers (#132).
- Keep unrelated and broken items out of owner profiles (#133).
- Improve paraphrase retrieval, grounding for compound questions, and title matching for `known_at` queries (#134).

## [2.19.1] - 2026-12-30

- Fix cleanup report sentence matching when a stored fragment starts with the previous sentence's closing quote (#130).
- Skip PostgreSQL parity for version-only release PRs and split other PostgreSQL parity runs across eight CI jobs (#127, #128).

## [2.19.0] - 2026-12-30

- Add a read-only legacy data cleanup report for reviewing existing knowledge without changing it (#123).
- Improve scoped semantic retrieval and run search stages concurrently to reduce latency (#124).
- Fix Antigravity MCP error messages and list response shapes, and update the onboarding docs (#125).

## 2.18.0 — Evaluation fixes for search, answers, intake and owner profiles (2026-12-30)

- Report active canonical knowledge and proposal counts by status, return clean misses for scoped entity lookups, and validate temporal filters. Keep extraction rationale out of canonical rationale and search indexing (#117).
- Index approved knowledge with its summary, tags and linked entities, and expose relevance scores for ranked results (#118).
- Ground answers in multiple approved items when needed, and abstain if the evidence does not support the full answer (#119).
- Filter low-value fragments during extraction before they become proposals (#120).
- Build owner profiles from owner-relevant approved facts rather than unrelated workspace knowledge (#121).

## 2.17.1 — Boot fix for upgraded installs (2026-12-28)

- Require `mcp>=2.4`. Upgrading an existing install kept an older MCP SDK that 2.17.0 cannot import, so the API did not start.

## 2.17.0 — Model routing, laptop bridge and agent workflows (2026-12-28)

- Route models by best available provider or lead-plus-worker mode, meter tokens and estimated costs per provider, and optionally use a laptop bridge to reach models running on another machine.
- Let a self-hosted Brain use the Antigravity CLI, Codex CLI or Claude Code installed next to it as model providers (`--kind antigravity_cli|codex_cli|claude_code`). Each call runs the official program with tools, MCP, plugins and user settings off, in an empty temporary folder; agents go first in the chain as zero-cost links, and a signed-out or failing agent falls through to the next provider. `openbrain models agents` shows what is installed and signed in. Hosted Brains refuse these kinds.
- **Behaviour change**: Mem0 `POST /v1/memories` now follows the workspace review policy. Under `always_review` (the default) memories stay pending, including for owners; in other modes a memory is approved only when the policy gates pass, the key has `reviews:write` and `auto_approve` is not `false`.
- Add a per-workspace model provider registry with vault-sealed key pools and an ordered fallback chain, speaking OpenAI chat, OpenAI Responses or Anthropic Messages (`openbrain models`, `/api/v1/model-providers`). Without an enabled provider, `BRAIN_LLM_*` behaves as before.
- Add durable agent runs, a catalog of specialist personas, and parallel sub-runs that can use optional external workers.
- Add hosted MCP Code Mode for composing scoped Brain operations in one call.
- Add shared job context, an episodic timeline with event and recording times, and a virtual folder view for knowledge.
- Improve answer coverage for conservative paraphrases supported by approved evidence.
- Tighten OAuth and operation-scope enforcement, bind bridge access to its user and workspace, and keep the Oracle backend port local-only.

## 2.16.0 — Governed capture, scoped reads, expiring facts and dreaming (2026-12-25)

- Add governed capture approval modes, trusted-key administration, and truthful MCP capture status and knowledge ids.
- REST read routes now enforce their operation scopes; existing scoped API keys are flagged for legacy broad reads rather than tightened automatically, and owners/admins can restrict them.
- Suggest expiry dates for temporary facts; confirmed expiries leave current reads while preserving history.
- Add a debounced workspace dreaming pass for duplicate annotations, relation refresh, and optional inferred proposals; canonical knowledge still requires review.
## 2.15.0 — Memory relations, owner profile, Supermemory v5 and memorybench (2026-12-24)

- The optional SupermemoryEngine uses Supermemory's v5 API; self-hosted deployments require `supermemory-server` ≥ 0.0.9.
- Owner profiles provide a maintained, scoped view of active approved knowledge through the API, MCP, CLI and console.
- Opt-in memorybench runner (`benchmarks/run_memorybench.py`): plays LongMemEval-S and LoCoMo through capture, approval and chat in throwaway workspaces, offline by default. Datasets download at run time against memorybench's sha256 pins. Sample scores in `docs/eval/memorybench.md`.
- Store governed `updates`, `extends`, and `derives` memory relations with inferred-fact review and scoped relation history.

## 2.14.0 — Truthful answers and a fact check (2026-12-24)

- **Whole sentences**: notes are no longer cut inside links, web addresses, file names, version numbers or abbreviations. Suggested wording drops list, bold and link marks; the source text and its quoted evidence stay exact.
- **Careful labels**: a sentence is filed as a decision or a lesson only when it says so. A single matching word is no longer enough; without a clear phrase it is a fact.
- **Says when it does not know**: answers need the approved facts to cover at least half of a question, weighted by how rare each word is in the workspace, and words such as "for" no longer count. On the fictional question set, wrong answers to questions it should decline fall from 26 of 50 to 10. Without a chat model an answer lists its quoted facts instead of running them together. The cost: without a model or embeddings, fewer reworded questions are answered (2 of 34, was 10) and one of 70 direct questions is now missed.
- **Fact check**: a new page shows approved facts nobody has confirmed one by one, cut-off ones first, each beside its source. Keep, fix or retire each, by button or keyboard. Approving or correcting a fact on its own counts as checking it; bulk and automatic approval do not.
- **Retire and restore**: `POST /api/v1/knowledge/{id}/retire` and `/restore` take a fact out of search, answers and agent context and put it back. The fact, its history and its evidence are kept, and both steps are audited. They need `reviews:write`, and no MCP tool can do either. `GET /api/v1/knowledge/checkup` and `/retired` list what needs checking and what was retired.
- **Backups**: a retired fact stays retired through export and restore. No database changes.

## 2.13.1 — Official app logos on Connectors (2026-12-23)

- Connectors cards show each app's official logo, bundled with the console; custom MCP servers show a monogram.

## 2.13.0 — Google profile in the account menu (2026-12-23)

- The account menu shows your Google picture, name and email, with initials as a fallback.
- Sign out keeps you signed in if the server can't end the session.
- The `users.picture_url` column is added at startup for validated provider profile pictures.

## 2.12.1 — Member console fix (2026-12-23)

- Members who aren't admins can load the console again; MCP setup tells them the client list is admin-only.

## 2.12.0 — Truly Agentic design and WebMCP (2026-12-22)

- **Truly Agentic design**: the console and sign-in use the trulyagentic.io look in light and dark. Home opens with a brain drawn from the workspace's own approved facts and waiting proposals. New visitors get light, or their system setting, instead of always dark; a saved choice is kept.
- **Every page in both themes**: the architecture page gains light and dark. Forms, tables, the audit list and phone layouts are aligned, no text is smaller than 12px, and a loading page shows plain rows.
- **WebMCP**: an open workspace offers browser agents five tools: search approved knowledge, ask, list pending reviews, save a source and open a view. None can approve, reject or delete.
- **Faster lists**: sources, knowledge, search, integrity, gardening, today and digest run a fixed number of queries however many rows there are.
- **Rate limits per caller**: limits now key on the whole credential, so agents whose keys share the `brn_live_` prefix no longer share one allowance, and invented credentials meet a limit per address. Settings are `BRAIN_RATE_LIMIT_AUTH_PER_MINUTE`, `BRAIN_RATE_LIMIT_WRITE_PER_MINUTE` and `BRAIN_RATE_LIMIT_READ_PER_MINUTE`; the earlier `MAX_REQUESTS` and `WINDOW` settings were never read.
- **Honest missing pages**: unknown API, health and asset addresses return 404 instead of the console page with status 200. The console page is revalidated on every load and has a content security policy; hashed assets are cached for a year.
- **Releases from a Mac**: the release archive no longer includes macOS metadata files.

## 2.11.0 — One-click Connectors (2026-12-22)

- **One-click Connectors catalog**: Curated hosted MCP apps connect through provider OAuth registration; workspace OAuth apps are managed in the console, connection health exposes reconnect actions, and bulk enable is limited to safe pending-review tools.
- **Generated vault key and SDK coverage**: The server can create its private local vault key file automatically; Python and TypeScript SDKs expose catalog, OAuth-app, and bulk MCP enable routes, with CLI OAuth secrets read only from stdin.
- **Session-based connector administration**: Both SDKs accept a human session instead of an API token for person-only routes. Members can manage their own MCP connection aliases and token credentials; server lifecycle and shared tool review remain admin-only. Catalog installs using token or no authentication appear as custom servers.
- **Alias-safe recovery and tool review**: OAuth reconnects target one eligible alias and omit revoked connections. Transient refresh failures leave connections active; successful OAuth resumes only reconnect-paused sync jobs. MCP tool detail matches human discovery, while bulk enable uses compare-and-set on tool definitions and screening state and reports raced updates as skipped.
- Disconnecting an account removes its agent tool grants.

## 2.10.0 — Connected tools (2026-12-21)

- **Connected-tools SDKs and CLI**: the Python and TypeScript SDKs now wrap provider plugin connections, sync and push triggers, tool discovery and execution, staged approvals, grants, webhooks, reviewed MCP servers, tool policies, and vault status. The Python CLI exposes the same workflows with stdin-only provider token input, untrusted-result labels, digest-pinned approval prompts, and JSON output.
- **Tool platform security hardening**: new vault entries use envelope encryption with key rotation and legacy reads; workspace tool policies are rechecked through approval; provider content is screened and flagged; per-actor tool reads and stages have database-backed limits. Optional PostgreSQL row-level security is off by default. See `docs/security-hardening-ops.md`.
- **Reviewed remote MCP plugins and declared-host proxy**: admins can import workspace-scoped MCP servers, refresh and review tool definitions, connect with a vault-backed token, public PKCE OAuth, or no auth, and enable only reviewed tools. Reads run as untrusted provider data; writes are staged with definition-hash approval binding. Static plugins may opt into a separate declared-host proxy service that is off by default; Google opts in without changing default service enablement.
- **Provider triggers**: Optional Google Calendar/Drive watches and Gmail Pub/Sub notifications only queue existing governed sync jobs; landed items emit title-only provider events subject to channel policy. Signed Brain/GitHub webhooks use encrypted one-time secrets and delivery deduplication. Push is opt-in and polling remains the fallback; see `docs/google-push-setup.md`.
- **Per-key provider tool access**: Owners grant individual API credentials specific tools on their provider connections. REST and hosted MCP discovery show only usable grants; reads require `tools:run`, writes require `reviews:write` and only stage for approval by the connection owner. Grant and credential revocation take effect immediately, and the console lists and revokes grants.
- **Google tool runtime**: Google read tools run through declared-host HTTPS egress and return explicitly untrusted results; optional capture creates private sources for proposal review. Separate Gmail draft/send, Calendar event and Docs creation services stage writes for approval by the provider-connection owner. A minimal tool-call log records names and hashes rather than argument values.
- **Answer baseline**: A 154-question set over a fictional company (`python -m brain.question_set`) loads its facts through the sources and approval endpoints in strict local mode and scores retrieval and answers through `answer_eval`. The baseline in `docs/eval/baseline.md` is 104/154 passed, recall@8 0.846, MRR 0.758 and 26 false answers. A test fails if any of these regress.
- **Plugin foundation**: Connectors and posting tools are now plugins described by JSON manifests (`api/brain/plugins/manifests`). Every plugin starts off; owners and admins switch each service on in Connectors. New `plugins`, `plugin_tools`, `connections`, `vault_entries` and `sync_jobs` tables; workspaces that already used a plugin keep it on.
- **Token vault**: Saved provider connections keep their tokens encrypted with `BRAIN_VAULT_KEY`, keyed by workspace and user, refreshed on the server and never returned. Connectors ingest through a saved connection, or a one-time token that is never stored.
- **Staged actions for any registered tool**: The approval queue accepts any enabled non-read tool and records its risk class (`write`, `destructive`, `external-send`) from the registry. Destructive and external-send actions need an owner or admin, and an approval can pin the payload digest.
- **Google sync**: A Google plugin with eight separate read-only switches: Gmail, Drive, Calendar, Docs, Sheets, Slides, Contacts and Tasks. Connect through Google consent (authorization code with PKCE; single-use, ten-minute state bound to the workspace and user who started it). The worker syncs each chosen service about hourly: new items become sources with proposals, changed items add a source version, and nothing is auto-approved. Needs `BRAIN_VAULT_KEY` and a Google OAuth client in `BRAIN_PLUGIN_OAUTH_CLIENTS`. New `oauth_states` and `synced_items` tables and sync-job scheduling columns.
- **Threat model**: `docs/threat-model.md` lists assets, actors and trust boundaries, each pinned to a regression test.

## 2.9.0 — Agent runs

- **Assign a goal**: Ask can queue a research question with an optional due date. A separate worker searches approved knowledge shared with workspace members and attaches the exact evidence it used.
- **Home and Agent runs**: Track what needs you, what is in progress, what is blocked and what is verified. Inspect run transcripts and evidence, stop a run and see when the worker last checked in. Owners and admins verify results against the current revision.
- **Proactivity**: Edit channel policies in the console. Saves are rejected when another admin changed the policy first.
- **Search vectors follow revisions**: Revised knowledge no longer matches on vectors computed from earlier wording.

## 2.8.2 — Console inner pages

- Updated page layouts, spacing and contrast in both themes. Added compact filters, improved keyboard navigation and focus when returning from details, and refined transitions for reduced motion.

## 2.8.1 — Phone layout polish

- **Phone layouts**: Borderless Today strip, active marker at the top of the bottom bar, single-row scrollable filters, header actions stacked under titles, unified form fields and labels, and cards that keep their contents inside (#35).

## 2.8.0 — Truly Agentic design system

- **Console redesign**: Restyled sign-in, navigation, Home, Review, Graph and every other console view with the Truly Agentic Optimism design system. Added a Continuum Gate mark, keyboard-scrollable Review evidence, and axe accessibility checks (#33).

## 2.7.0 — Redesigned console

- **Design system and navigation**: Introduced the shared console design system, top and bottom navigation, and the three-column Review experience (#29).
- **Home**: Rebuilt the Home page around Ask, recent activity, and the Gardening panel (#30).
- **Graph**: Added the two-sided map, accessible Outline, and source facts panel (#31).

## 2.6.0 — Simpler console and readable Brain graph

- **Console navigation and Home**: A seven-item primary sidebar with a collapsible More group; Home brings Ask your Brain and recent sources together.
- **Brain graph**: A source-centred graph map with a facts side panel.
- **Readable knowledge**: Markdown residue is cleaned up for display only; stored statements remain unchanged.
- **Knowledge browsing APIs**: `GET /api/v1/knowledge?limit=` supports up to 500 items (default 50); the new read-only `GET /api/v1/knowledge/{id}` also returns replaced records.
- **Read-only replaced records**: Browse evidence, revision history, and dates without editing replaced facts.

## 2.5.1 — Read-only agent keys

- Enforce existing operation scopes on REST, Mem0, connector, import, and hosted MCP write operations.
- Report the installed Brain version in hosted MCP server information.
- Restrict shared OAuth app credentials to workspace administrators.
- Check connection ownership before renaming aliases.
- Limit scratch-note deletion to its author except for unrestricted administrators.
- Require review authorization for direct Mem0 approvals; otherwise leave proposals pending.

## 2.5.0 — Own Your Brain: Personal Install, Chat Imports & Agent Access

- **Agent access controls**: API credentials can carry a public/internal/private read ceiling that intersects role access. OAuth access and refresh tokens remain bound to the originating credential and are invalidated on revoke. Owner/admin activity lists show safe actor labels and readable citations; the console, Python SDK, and `openbrain agents` CLI manage credentials. Credentials capped below private cannot access Studio interviews, drafts or harness turns; default role-based access is unchanged.
- **Transfer and restore emptiness**: `token.*` access-management audit rows no longer block empty-workspace checks and remain retained; any other audit action still makes a workspace non-empty.
- **ChatGPT and Claude chat imports**: Preview or import selected provider exports as private transcript sources and review proposals through the live console or `openbrain import-chats`; assistant turns are excluded by default, duplicate source content is skipped, unreadable conversations are reported and skipped, and imports never auto-approve.
- **Workspace transfer**: `POST /api/v1/transfer/preview` and `POST /api/v1/transfer` or **Backup & Restore → Move a Brain here** import a backup (plain or encrypted) from another workspace into a new, empty one. An owner or admin must confirm the empty target and type back the source workspace id. Every row gets a fresh id and every reference is rewritten, so source excerpts, proposal evidence and knowledge revision history stay linked while the source workspace can stay on the same deployment. Grants, API keys, members, sessions, connections and audit actor ids are dropped and listed in the preview; no credential is created. `POST /api/v1/restore` still refuses a backup from another workspace.
- **Personal install**: Build an installable wheel with `make wheel`; `open-brain serve` runs a private, offline-capable local Brain with a bundled console and generated owner token.
- **Backup passphrase transport**: Passphrase exports use a Unicode-safe JSON body on `POST /api/v1/export`; `GET /api/v1/export` retains the `X-Brain-Encryption-Passphrase` header for ASCII/Latin-1 values. Requests using a `passphrase` query parameter are rejected with HTTP 400.

## 2.4.0 — Schema v4 Encrypted Backups & Ecosystem Ingestion (GitHub + Slack)

- **Schema Version 4 Backups**: Backups now preserve all bi-temporal fields (`valid_from`, `valid_to`, `superseded_by`) and proposal conflict radar metadata (`conflict_with_id`, `conflict_note`).
- **Passphrase-Encrypted Backups**: Optional authenticated Fernet encryption (AES-128-CBC + HMAC-SHA256), with keys derived using PBKDF2-HMAC-SHA256 (100,000 iterations and a random 16-byte salt). Available via `POST /api/v1/export` with a JSON passphrase body or `GET /api/v1/export` with the `X-Brain-Encryption-Passphrase` header and `POST /api/v1/restore`.
- **Backward-Compatible Disaster Recovery**: Full backward compatibility for Schema Version 3 backups.
- **GitHub Content Connector**: Fetches issues, pull requests, comments, and repository markdown files via `POST /api/v1/connectors/github/ingest`.
- **Slack Content Connector**: Ingests channel conversation history and message threads via `POST /api/v1/connectors/slack/ingest`.

## 2.3.0 — Supersession Graph Edges & Semantic Embedding Sync

- **Evolutionary Supersession Graph**: `build_graph` emits directed `updates` edges linking superseded knowledge to its active superseding version.
- **Time-Filtered Graph Query**: `GET /api/v1/graph?include_superseded=true` allows visualizing the complete evolution of ideas over time or filtering to active knowledge.
- **On-Demand Embedding & Full-Text Reindexing**: `POST /api/v1/knowledge/reindex` recomputes vector embeddings and syncs the ranked FTS index across the workspace.

## 2.2.0 — Policy-Driven Deterministic Auto-Approval

- **Configurable Workspace Auto-Governance**: Deterministic `WorkspacePolicy` model gating low-risk, verified proposal approval without model hallucination risk.
- **Multi-Gate Policy Checks**: Gates auto-approval strictly on allowed proposal types, sensitivity ceiling, zero conflicts, and clean critic passes.
- **Audit Provenance**: Every auto-approved item emits a `proposal.auto_approved` event citing the exact policy rules matched.
- **Policy Management API**: `GET` and `PUT` `/api/v1/workspaces/{slug}/policy` for workspace admins.

## 2.1.0 — Bi-Temporal MCP Protocol & Time-Travel Console

- **Bi-Temporal MCP Tools**: Updated `search_brain` with `as_of` timestamp and `include_superseded` flags across stdio and hosted Streamable HTTP MCP.
- **MCP Conflict Radar**: `list_pending_reviews` surfaces `conflict_with_id` and `conflict_note` to agent reviewers before decisions are made.
- **Web Console Time-Travel Bar**: Interactive `datetime-local` picker, "Include superseded" toggle, and reset button on `BrainView`.
- **Temporal Validity Badges**: `KnowledgeCard` chips displaying validity intervals (`From: ...`, `Until: ...`) and supersession links.

## 2.0.0 — Production Release: SDKs, Mem0 drop-in shim & Provenance Benchmark

- **Official Python SDK (`openbrain`)**: Zero-dependency client in `sdks/python` supporting `add()`, `search()`, `ask()`, `proposals()`, `approve()`, `batch_approve()`, `reject()`, and `history()`.
- **Official TypeScript SDK (`@openbrain/sdk`)**: TypeScript client in `sdks/typescript` with strict types, bi-temporal search, batch governance, and native Node 24 test suite.
- **Mem0 Drop-In Compatibility Shim (`api/brain/mem0_shim.py`)**: Full API compatibility at `/v1/memories` (`POST`, `GET`, `DELETE`, `/search`), allowing existing Mem0 applications to migrate with zero code changes.
- **Provenance Benchmark Suite (`benchmarks/run_provenance_benchmark.py`)**: Published benchmark testing 4 dimensions: 100% Hallucination Rejection, 100% Citation Link Integrity, 100% Bi-temporal Time Travel, and Ingestion Conflict Radar.

## 1.9.0 — Bi-Temporal Knowledge, Conflict Radar & Fast Review

- **Bi-Temporal Canonical Knowledge**: Added `valid_from`, `valid_to`, and `superseded_by` to `Knowledge`. Time-travel queries supported via `as_of` timestamp on `/api/v1/knowledge` and `/api/v1/search`.
- **Pre-Ingestion Conflict Radar**: `check_proposal_conflict()` flags direct contradictions and topic conflicts before human approval, populating `conflict_with_id` and `conflict_note` on incoming proposals.
- **Fast Review & Batch Governance**: Batch approval and rejection endpoints (`POST /api/v1/proposals/batch-approve` and `POST /api/v1/proposals/batch-reject`).
- **Workbench Inbox Acceleration**: Multi-select checkboxes, batch action buttons, keyboard shortcuts (`j`/`k` navigation, `x` selection), and Conflict Radar warning banner with one-click supersession toggle.

## 1.8.0 — Native Span-Verified LLM Extraction Engine

- **Provider-Agnostic LLM Extraction**: `LLMExtractionEngine` connects to any standard OpenAI-compatible `/v1/chat/completions` provider (OpenAI, Gemini, Groq, Ollama, vLLM, llama.cpp), eliminating reliance on external proprietary binaries.
- **Anti-Hallucination Guard (`verify_span`)**: Strict verbatim byte and offset verification against immutable source documents. Fabricated or paraphrased quotes are rejected fail-closed before human review.
- **SourceSpan Citation Linking**: Validated facts link to exact character offsets on `SourceVersion`, with `ProposalEvidence` binding and critic pass checks.

## 1.7.0 — Green Baseline & Production Security Middleware

- **Supply-Chain Dependency Pinning**: Pinned all 19 `"latest"` web dependencies in `web/package.json` to exact locked versions.
- **Frontend Quality**: Zero ESLint warnings or errors (`npm run lint` clean).
- **Hermetic Test Environments**: Isolated temporary SQLite databases per test session in `api/tests/conftest.py`.
- **Production Configuration Validation**: `Settings.validate_for_production()` enforces secure secrets, tokens, and origins when `BRAIN_ENV=production`.
- **Security Middleware Suite**: `RequestIdMiddleware` (`X-Request-ID`), `SecurityHeadersMiddleware` (HSTS, frame options, nosniff, strict referrer), `RateLimitMiddleware` (sliding window limit), and `AccessLogMiddleware`.

## 1.6.8 — Today Summary, "Couldn't Answer" Log, and Console Cleanup

- **"Couldn't answer" log.** Every question the Brain declines, from the
  Playground or an agent's `ask_brain`, is recorded. Repeats of the same
  question (same significant words) are counted on one row. A row closes on
  its own when the question is later answered from approved knowledge, and
  opens again if it is declined again. The Playground lists the open
  questions, most asked first, each with "Capture an answer" (which opens the
  Capture page with the question as its title) and "Dismiss". Owners and
  admins only: `GET /api/v1/unanswered`,
  `POST /api/v1/unanswered/{id}/dismiss`.
- **Today.** The Overview now opens with what needs a person: suggestions
  to review (and how long the oldest has waited), approved items that need
  gardening, questions the Brain couldn't answer, watched folders that
  failed to sync, new sources since yesterday, items approved this week and
  agents' live notes. Each line goes to the view that handles it.
  `GET /api/v1/today` returns the same list, read through the caller's scope.
- **Preview pages are out of the live console.** The mock-up pages
  (Workspaces, Turns, Proactivity, Insights, API Keys, Requests, Settings)
  are no longer in the console's navigation or command palette. The demo
  still shows them.

## 1.6.7 — Agent Working Memory: Expiring Scratchpad, Unreviewed Source Search, and pgvector

- **Agent scratchpad.** Agents keep short-lived working notes with the MCP
  tools `scratch_write` and `scratch_read` (scopes `memory:write` /
  `memory:read`). A note belongs to the credential that wrote it, expires
  after 7 days by default (`BRAIN_SCRATCHPAD_DEFAULT_DAYS`, at most
  `BRAIN_SCRATCHPAD_MAX_DAYS`), and is never searched, cited or answered
  from. `scratch_promote` files a note as a source, so its claims reach the
  review queue like any capture.
- **Search over unreviewed sources.** `search_sources` (MCP) and
  `GET /api/v1/search/sources` find sentences in the latest version of every
  readable source, each labelled "unreviewed", or "approved" with the item
  that rests on it. Agents are told to treat unreviewed text as evidence to
  check, never as an answer.
- **Working Memory page.** The console's Working Memory view is now live: it
  lists agents' notes (promote or delete) and searches source text with the
  same labels.
- **pgvector.** On PostgreSQL with the `vector` extension, embeddings are
  mirrored into a `vector` column by a trigger and searched in SQL with an
  HNSW index per dimension, instead of loading every embedding into Python.
  Without the extension nothing changes. CI's Postgres job now runs on
  `pgvector/pgvector:pg16`, so both paths are tested.

## 1.6.6 — Keeping Knowledge Current: Dates, Review, Expiry, and Weekly Gardening Digest

- **Dates on approved knowledge.** Each item can say when it was true
  ("as of"), when someone should check it again ("review by"), and when to
  stop using it. Claims that look like they change (prices, owners, plans,
  "currently") get a review date 90 days out at approval, editable in the
  review editor. Approving an update restarts the clock.
- **"Still true" in one click.** The knowledge card's Dates section confirms
  an item and schedules the next review, or edits the dates. Neither creates
  a revision, and both are audited.
- **Answers respect dates.** Expired items are never cited as answers (they
  can show as near matches, labelled). Items due for review are cited with a
  flag, and agents see "as of" and "due for review" in `search_brain` and
  `context_pack`.
- **Gardening.** A report of what needs a person: due for review, expired,
  source changed, possible conflicts, possible duplicates and items not used
  in 120 days, each linking to the item. It's on the Overview, at
  `GET /api/v1/gardening`, and sent weekly through Hermes via
  `POST /api/v1/routines/gardening/send` or
  `python -m brain.gardening <workspace> --send` (see docs/operations.md).
- **Fix: the daily digest is scoped.** `/api/v1/routines/digest` counted and
  listed proposals and knowledge across every sensitivity, so a member's
  digest could quote private proposals. It now reads through the caller's
  scope.

## 1.6.5 — Written Answers Checked Per Sentence, and a Question Test Set

- **Answers in plain words, checked sentence by sentence.** With a chat model
  configured, answers are written from the approved items that answer the
  question, and every sentence lists the items it relies on. A sentence is
  dropped if it cites nothing it was given, uses mostly words its items do
  not contain, or has a number its items do not contain. If nothing
  survives, the answer quotes the approved statements as before. The
  Playground shows citation numbers per sentence and how many were dropped;
  `ask_brain` returns the same `sentences`. `BRAIN_LLM_WRITE_ANSWERS=false`
  turns this off.
- **Better first citation.** Answering items are reranked by how much of the
  question they cover, and up to five go to the writer.
- **Question test set.** "Save as test question" in the Playground records
  the question with the items it cited (or as one the Brain should not
  answer). "Run" scores the whole set: passed, answered correctly, found in
  the top 8, abstained correctly, false answers, and questions that need
  updating. Runs are kept so changes can be compared. Owners and admins only;
  also `python -m brain.answer_eval <workspace>` from a shell. The set is
  included in full backups.

## 1.6.4 — People, Companies and Projects Linked to Approved Knowledge

- **Entities.** Approved knowledge can now be linked to the people,
  companies, projects and topics it is about. The model suggests them with
  each claim, and names the workspace already knows (including aliases) are
  suggested without a model. The reviewer edits the list in the review
  editor, and approval creates the links.
- **People & projects page.** Browse entities by kind, see everything
  approved about one, see who or what it is most often mentioned with, add
  one by hand (approved items that already name it are linked), rename it
  (the old name is kept as an alias) or merge duplicates. Knowledge cards
  show their entities.
- **Private names stay private.** An entity is visible only through
  approved knowledge the caller may read.
- **API and agents.** `GET/POST /api/v1/entities`, `GET/PATCH
  /api/v1/entities/{id}`, `POST /api/v1/entities/{id}/merge`,
  `GET /api/v1/knowledge?entity=`. The graph gains `entities` and `mentions`
  edges. MCP adds `list_entities` and `entity_profile`, and `search_brain`
  takes `about=`. Backups include entities and their links; older backups
  still restore.

## 1.6.3 — Model-Written Claims, Update Proposals & Agent Tools

- **Claims written by a model, pinned to exact quotes.** Set
  `BRAIN_LLM_BASE_URL` (plus `BRAIN_LLM_API_KEY`, `BRAIN_LLM_MODEL`) to any
  OpenAI-compatible chat endpoint and intake proposes self-contained claims
  instead of raw sentences. Every claim must quote the source verbatim or it is
  dropped, and the quote is stored as the proposal's span. Proposals carry the
  model's confidence. Without a model, or when it fails, the deterministic
  extractor runs as before. Limits: `BRAIN_LLM_WINDOW_CHARS`,
  `BRAIN_LLM_MAX_WINDOWS`, `BRAIN_LLM_MAX_CLAIMS_PER_VERSION`.
- **Updates instead of duplicates.** A proposal that changes an approved fact
  is labelled "Updates existing" (or "Contradicts existing") and shows the
  current wording. Approving it revises that item, keeping its history and
  recording the new source on the revision. "Add as a separate item" keeps the
  old behaviour (`as_new: true` on approve).
- **Agent tools.** `get_knowledge`, `related_knowledge` and `context_pack` let
  agents read an item in depth, follow its links and get a cited brief for a
  task. `propose_update` lets an agent suggest a correction with evidence; it
  lands in the review queue and changes nothing until approved.

## 1.6.2 — Reviewable Intake, Batch Review, Honest Answers & Tags

- **Intake proposes less, and better.** A source version no longer turns every
  sentence into a proposal. Headings, lead-in lines, table rows and bare links
  are skipped; sentences unchanged from the previous version are not offered
  again; statements the workspace already holds (pending, approved or
  rejected) are dropped as duplicates, but a negated statement is never treated
  as a duplicate of its positive form; and at most
  `BRAIN_MAX_PROPOSALS_PER_VERSION` (default 12) of the strongest candidates
  are proposed. Every span is still stored as evidence, and the audit entry
  records how many were skipped and why. Engine-derived facts use the same
  workspace-wide de-duplication.
- **Staleness is per fact.** A new source version only marks approved
  knowledge stale when the sentence it rests on changed.
- **Batch review.** `POST /api/v1/proposals/review` approves (as written) or
  rejects a selection; `POST /api/v1/sources/{id}/proposals/dismiss` rejects
  the rest of one source. The Inbox groups proposals by source, adds
  checkboxes with Approve/Reject, a two-step "Dismiss rest", and editable tags.
- **Answers do not overclaim.** `/api/v1/chat` and `ask_brain` only cite
  items that cover most of the question's topic terms (or, with embeddings,
  are semantically close per `BRAIN_ANSWER_MIN_SIMILARITY`). Weaker matches are
  returned as `near_matches` with `grounded: false`. The templated extraction
  rationale no longer counts toward a match.
- **Ranked search is scoped before its limit.** The FTS5 and tsvector queries
  now filter by workspace and sensitivity inside SQL, so another workspace's
  rows can no longer crowd a caller's matches out of the top N.
- **Tags on knowledge.** Approved knowledge keeps the proposal's summary and
  tags (editable at approval), exported in backups, and filterable with
  `GET /api/v1/knowledge?type=…&tag=…` and `search_brain(type, tag)` over MCP.
- **Graph.** Same-source facts are linked as a chain rather than all-to-all,
  and semantic `derives` edges need cosine ≥ 0.5 (was 0.35).

## 1.6.1 — developer-app credentials onboarding + custom domain

- Composio-style developer-app credentials panel in the Connections hub:
  copyable redirect URL with portal instructions, prefilled removable OAuth
  scopes (LinkedIn org scope behind a Community Management warning),
  per-credential hints, verb-phrase tool names. Scopes are editable on the
  broker independently of credentials.
- Custom domain: `brain.trulyagentic.io` (console + MCP) and
  `bridge.trulyagentic.io` (broker, LinkedIn callback), TLS via Caddy on the
  Oracle Always Free VM. Zoho mail and the Vercel `www` record preserved.
- The site's console CTA (`build:site` / `vercel.json`) now targets the new
  console origin.

## 1.6.0 — mcp-auth-bridge integration (connections + staged actions)

Open Brain becomes the human control plane for the OAuth/tool broker:
`bridge_client.py` talks to the mcp-auth-bridge control plane, the Connections
hub lists connected LinkedIn/X accounts (credentials stay masked end to end),
`/api/v1/oauth/verify` redeems the broker's single-use session_uri as the
signed-in caller, and a staged action queue gates every mutating tool call
behind an explicit Approve that executes exactly once and records the returned
post URN. Bridge not configured means 503 and nothing else changes.

## 1.5.0 — Content connectors (context-stack port, part 4 of 4)

Fetch one document from Google Drive / Notion / OneDrive into the review queue
(`connectors.py` + `POST /api/v1/connectors/{provider}/ingest` + console
Connectors view). External content becomes a source + proposals for human
review — never canonical. Ports Supermemory's provider boundary; the provider
token is read-only and never stored. A provider outage is a clean 502 and never
blocks reads, review, or export.

## 1.4.0 — Richer extraction (context-stack port, part 2 of 4)

Proposals now carry a **summary + tags** — the shape the hosted Supermemory
engine derives, kept locally so the review queue is useful with no provider.
`extraction.py` ports `code-chunk`'s `ChunkOptions` chunking strategy
(boundary-respecting paragraph→sentence splits, size cap, overlap) plus
summarize/tag fallbacks; `add_source_version` enriches every proposal with them.
Everything is proposal metadata for the human reviewer — never canonical truth.

## 1.3.0 — Knowledge graph (context-stack port, part 3 of 4)

A read-only relationship graph over sources + approved knowledge, reusing the
Supermemory `memory-graph` data contract (`GraphApiDocument`/`GraphApiEdge`),
edge-derivation (`computeEdges`: document→memory + `memoryRelations`), and
`lib/similarity.ts` cosine for the semantic `derives` edges. `GET /api/v1/graph`
returns scope-narrowed documents + edges; the console **Brain Graph** view
renders them (sources as hubs, edges coloured by type). Read-only — never
proposals and never a canonical write.

## 1.2.0 — Hybrid retrieval (context-stack port, part 1 of 4)

Filling Open Brain's roadmap gaps using the Supermemory stack as an infra
reference — porting retrieval/graph/connector/extraction patterns into the
governed proposal→approve→canon model (never their auto-memory-write product),
keeping Open Brain's UI and identity.

### Hybrid retrieval (vector + keyword)

- **`embeddings.py`** — pluggable embedders: `OpenAICompatibleEmbedder` (real
  neural semantics via `/v1/embeddings`, configured with `EMBEDDING_BASE_URL`) and
  `HashingEmbedder` (deterministic lexical, **test-only**). `get_embedder()`
  returns the neural provider when configured, else **None** → keyword-only.
- **Vector channel + reciprocal-rank fusion** (`retrieval.py`): `vector_search`
  (cosine over stored knowledge embeddings) fused with the FTS keyword rank via
  RRF (`_rrf`); `hybrid_search` wires it into `search_knowledge` / `ask_brain`.
- **Embeddings on approval** (`services.py`): each approved statement is embedded
  (statement + rationale) and stored on `knowledge` (`embedding`, `embedding_model`).
- Migration `add_knowledge_embedding()` adds the nullable embedding columns.

### Correctness (found and fixed)

- **FTS sync never committed** its separate session, so the full-text index
  silently lost every approval until the next `rebuild_fts` (masked by the ILIKE
  fallback). Fixed: `sync_fts_insert`/`update` now commit.
- **Abstention guard:** the lexical hashing embedder's hash collisions can
  false-match unrelated text, which broke the abstention guarantee (a member got
  a grounded answer to a private-only question). It is now **never** the retrieval
  default — only an explicit test utility. Abstention restored.

`api/tests/test_retrieval_hybrid.py` covers embedding-on-approval, vector
ranking, RRF fusion, and the keyword-only fallback.

## 1.1.1 — Hosted Streamable HTTP MCP

First-party remote MCP comparable in *shape* to hosted MCP products (public
`/mcp` URL + OAuth client connect), while keeping Open Brain invariants:
read-only tools, human approval → canonical, no write-memory authority.

### Hosted MCP

- **`/mcp` Streamable HTTP** (`mcp_hosted.py`) — official MCP transport clients
  can add as `{ "url": "https://<host>/mcp" }`.
- **OAuth 2.1** (`mcp_oauth.py`) — dynamic client registration, authorize,
  paste Brain machine token on consent, PKCE code + refresh. Access/refresh
  tokens and clients stored in SQLAlchemy tables (survive Cloud Run cold starts).
- **Dual Bearer auth** — OAuth-issued tokens **or** raw `brn_live_…` / owner
  token as `Authorization: Bearer` (agents that set headers skip the browser).
- Tools remain the same read-only set (`brain_status`, `search_brain`,
  `ask_brain`, `list_pending_reviews`, `inspect_brain_integrity`), bound to the
  **caller's** workspace/role — never owner-by-default.
- Env: `BRAIN_MCP_HOSTED` (default true), `BRAIN_PUBLIC_BASE_URL` (issuer +
  resource base; set to the Cloud Run HTTPS origin in production).
- Stdio MCP and legacy `/api/v1/mcp/*` remain.
- **`capture_source` intake tool** (stdio + hosted): an agent files raw material
  as a source and candidate proposals for human review. Marked honestly
  `read_only_hint=False` (it writes proposal rows) but strictly non-approving
  and non-canonical — no tool can mint truth. Gated by `sources:write` exactly
  like REST `POST /api/v1/sources`; audit attributes the machine caller.
- **Connection registry** (`mcp_connections` + `GET /api/v1/mcp/connections`):
  which MCP clients have reached a workspace (owner/admin only, telemetry only
  — never a credential). Covers BOTH auth shapes — OAuth-issued clients and
  direct-bearer agents such as Antigravity — with principal, role, call count,
  last-seen and an `active`/`idle`/`expired` status. The console's **Agents &
  MCP** view renders it. User-agent is captured by an outermost ASGI middleware
  so a connection can name its client; principal previews are always
  `token_preview`-masked so a raw secret never lands in the registry.

### Docs / tests

- `docs/agent-integrations.md` documents the three surfaces.
- `api/tests/test_mcp_hosted.py` covers discovery, Bearer tools, and the full
  register → authorize → consent → token exchange path.
- `api/tests/test_mcp_connections.py` covers the connection registry: bearer
  visibility, credential-leak protection, per-client idempotency, admin gate.

## 1.1.0 — Human identity (v1.1, part 1)

First commit of the identity milestone: a real human identity model and the
trust boundary that produces it. Machine credentials keep working exactly as
they did, and identity stays optional.

### Identity

- **`users`**: a person, keyed on `(provider, provider_subject)` — the
  provider's stable external identity. Email is deliberately *not* a key: a
  provider may reassign an address, and keying on it would let a new person
  inherit the old one's memberships.
- **`workspace_members`**: a person's access to one workspace and the role they
  hold. The human counterpart to `workspace_grants` (a machine credential),
  kept as a separate table on purpose — a token is not a person and a person is
  not a token, so an audit trail that conflated them could never say who acted.
- **Identity provider boundary** (`identity.py`): identity is an *assertion from
  an identity provider*, verified before anything is written. Nothing in a
  request body, query parameter, or model output can name a user. A provider
  that fails to verify leaves no trace in `users`, because verification happens
  before the write. Verification failures raise one uninformative message
  (`Sign-in failed`) so the error is not a user-enumeration oracle.
- `VerifiedIdentity` is the only thing that may reach `upsert_user`; a hosted
  provider (Google, Firebase) is a drop-in that returns the same shape, behind
  a one-method `IdentityProvider` protocol.
- Deactivating a person revokes every workspace immediately (`is_active` is
  consulted on every membership read) — no walking the membership table.

### Credential boundary

- `WorkspaceAccess` now records `actor_kind` and `actor_id`, so an audit row can
  say a person acted rather than that a token did. `principal` alone is
  ambiguous: it holds a raw token or a user id depending on which class resolved
  it.
- Pinned by tests in both directions: a `User` row is not sendable in
  `X-Brain-Token`, and a machine token never creates or implies a `User`.
- The machine-token path is byte-for-byte unchanged for existing callers
  (`actor_kind="token"`, `actor_id=None` defaults).

### Optional by construction

With `identity_provider` unset, `get_identity_provider()` returns None and the
whole machine-token surface behaves as before — invariant 10 holds. A typo in
the provider name raises rather than silently disabling login, because an
operator error must be visible and fail closed.

### Login and sessions

- `POST /api/v1/auth/login` exchanges a **provider credential** for a session;
  `POST /api/v1/auth/logout` ends it; `GET /api/v1/auth/me` reports who is
  signed in and what they belong to.
- **The session secret is never stored.** Only its SHA-256 hash is written to
  `user_sessions`, so an export, a backup, or a leaked dump yields no usable
  session. The raw value appears exactly once, in the login response.
- **Sessions and machine tokens travel in different headers** —
  `X-Brain-Session` vs `X-Brain-Token` — and resolve through different tables.
  Neither is accepted where the other belongs, and sending *both* is refused
  rather than silently picking one: a request whose actor is ambiguous is
  exactly what the separation exists to prevent.
- **Login grants identity, not reach.** A sign-in creates a `User` and a
  session but reaches no workspace until `workspace_members` says so. Inviting
  someone and accepting their sign-in are different acts by different people.
- **Revocation is immediate without a session walk.** Reach is resolved per
  request, so dropping a membership or deactivating a person takes effect on
  the next call even though their session rows still exist.
- Login failures are one indistinguishable 401 for an unknown person, a wrong
  credential, and a deployment with no provider configured — the route cannot
  be used to enumerate people or fingerprint which providers are enabled.
- Logout is idempotent and answers 204 even for an unknown secret, so it is not
  a validity probe.

Full suites: **319 passed on SQLite** (28 new), **337 passed on PostgreSQL**.

### Audit attribution

The final v1.1 piece: an audit event says **who** acted, not merely that
something happened.

- `audit_events` gains `actor_kind` and `actor_id`. `user` carries a `users.id`;
  `system` means no caller was resolved; `token` carries only a
  **non-recoverable preview** of the machine credential.
- **The raw token is never written to the audit log.** An audit table that
  stored live credentials would be a credential store with a misleading name,
  and every backup and export of it would leak access. A test asserts the raw
  value appears in no column of any row.
- **Work nobody asked for is not blamed on anyone.** Engine derivation, startup
  backfill, and scheduled routines record `system` rather than inventing a
  human or crediting a token that did not act. Passing `actor=None` is the
  honest answer for those paths.
- The migration is additive and idempotent with a `system` default, so an
  existing audit trail keeps working and — importantly — an old row never
  claims a human that it cannot name.

Full suites: **332 passed on SQLite** (13 new), **350 passed on PostgreSQL**.

### Hosted Postgres (Neon)

- Neon free project `digital-brain` is the hosted database. Connection URL lives
  only in `~/.digital-brain/neon-database-url` (mode 600) and, at deploy time, in
  Secret Manager (`brain-database-url`) — never in git, never in plain Cloud Run
  env vars.
- `scripts/deploy-cloud-run.sh` auto-loads that file and mounts it as
  `BRAIN_DATABASE_URL`. Without it, the image keeps ephemeral `/tmp` SQLite and
  the script warns.
- Live restart proof on Neon 18: capture → approve → new process → search hits +
  grounded chat with citations.
- Secret Manager IAM grants for the runtime SA now **fail the deploy** instead of
  logging a soft note — a green build with a failed revision was the first live
  ship failure mode.

### Hosted engine embeddings

- Bake `Xenova/bge-base-en-v1.5` quantized ONNX into the image at build time
  (`scripts/fetch-embedding-model.sh` → `/opt/engine/models`).
- `engine/entrypoint.sh` seeds `SUPERMEMORY_DATA_DIR/models` from that cache on
  every cold start. Cloud Run's `/tmp` is empty tmpfs; Hugging Face 429 on Google
  egress was the cause of live `degraded: true` / "no model provider" with a
  valid `PROXY_API_KEY`.

## 1.0.2 — Retrieval persistence and PostgreSQL correctness

A PostgreSQL readiness pass found that the default SQLite deployment had been
silently losing its own approved knowledge on every restart since M2. The bug is
fixed on both dialects, PostgreSQL is now genuinely supported rather than
nominally, and the restart is a permanent release gate.

### Critical — search broke after the first restart

- **Ranked search returned nothing once the index was rebuilt (critical, on the
  default database).** `knowledge_fts` was declared `content=''` — a *contentless*
  FTS5 table, which stores no column values. `SELECT knowledge_id` therefore
  returned `NULL` for every row, `search_fts` handed back `[None, None, …]`, and
  that truthy list made `search_knowledge` take the ranked branch, match
  `id IN (NULL)` against nothing, and return `[]` — never reaching the ILIKE
  fallback that would have found the row. Because `rebuild_fts()` runs in
  `lifespan`, the trigger was the *second* boot: capture and approve normally,
  restart, and the Brain could no longer find any of its own canonical knowledge
  while every question abstained. Proven end-to-end before and after the fix
  (`grounded=False, citations=0` → `grounded=True, citations=1`).

  Fixed with three independent guards, because any one alone still leaves a path
  into a silent false abstention: the table is declared with content stored,
  `NULL` ids are filtered out of the ranked list, and ranked ids that resolve to
  zero workspace-visible rows fall through to ILIKE. An existing deployment still
  carrying the old index **self-heals on the next boot**, and stays correct even
  before it does.

- **A test-design failure let it ship.** Unit tests never boot the lifespan, so
  the index stayed empty and a broken index looked identical to a fresh one; and
  `test_retrieval.py` asserted only `len(results) >= 1`, which `[None]` satisfies.
  That assertion now checks the returned identity, and
  `api/tests/test_restart_gate.py` runs the whole lifecycle — create → approve →
  close app → **start it again** → search → grounded answer → citation still
  carries its exact excerpt — as two separate application lifespans in
  subprocesses against one persistent database, on both dialects.

### Index versioning

- `SEARCH_INDEX_VERSION = 2` is persisted in `search_index_state` and compared on
  boot. A deployment whose stored version is behind (or absent) is rebuilt rather
  than trusted, which turns "old index schema silently misbehaves" into "old
  schema detected → rebuild → version recorded". The version is written only
  *after* the rebuild has actually indexed rows.

### PostgreSQL support

PostgreSQL is a first-class database now, not a config value that degraded:

- **Ranked search existed only as SQLite FTS5.** PostgreSQL has no virtual
  tables, so `_ensure_sqlite_fts5` raised; the exception was swallowed without a
  rollback, which **aborted the entire transaction** and made unrelated routes
  500 — `POST /api/v1/chat` failed while GETs kept working, which made a
  search-index problem look like a chat-handler problem. Every failure path now
  rolls back, and PostgreSQL gets its own `to_tsvector` + `ts_rank_cd` path over
  an expression GIN index. Verified in use at scale, not just present: at 5,000
  rows the plan shows `Bitmap Index Scan on knowledge_tsv_idx`, 10/10 needles
  found, ~0.8 ms.
- **Term semantics differed between dialects.** `plainto_tsquery` ANDs its terms
  while FTS5 and the ILIKE fallback OR them, so a multi-word question could
  answer on SQLite and *abstain* on PostgreSQL. Since abstention is this
  product's safety signal, over-abstention is a correctness bug rather than a
  ranking nit; terms are now OR'd on both.
- **`/api/v1/usage` and `/usage/top` 500'd.** `top_used` relied on SQLite's
  `GROUP BY` extension, selecting columns it did not group by; PostgreSQL raises
  `GroupingError`. The functionally dependent columns are now grouped
  explicitly, which cannot change which rows return.
- **Migrations are dialect-aware and safe.** Relaxing `proposal_evidence`'s
  NOT NULL used a table rebuild on both dialects; PostgreSQL now takes the native
  `ALTER COLUMN … DROP NOT NULL`, with no rebuild and no data movement. Idempotent
  across repeated boots, FKs intact.
- **The same rebuild dropped a foreign key on both dialects.** Its DDL re-declared
  only two of three keys, silently losing
  `proposal_evidence.proposal_id → proposals.id` on any legacy upgrade — an
  integrity hole in the audit trail, invisible until something tried to insert an
  orphan. The rebuild now preserves all three, and `test_migration_fks.py` asserts
  the *exact* targets rather than a count, so a future migration that keeps three
  keys but points one at the wrong table still fails.

### CI

- A dedicated `postgres-parity` job runs the whole suite against a real
  PostgreSQL 16 service, with `BRAIN_REQUIRE_POSTGRES_TESTS=1` so a missing or
  misconfigured service **fails the job instead of reporting "14 skipped, green"**.
  Two guard steps assert the service is reachable and that the suite's engine
  dialect really is PostgreSQL, because `conftest` previously hardcoded
  `BRAIN_DATABASE_URL` to SQLite — a step named "full suite against PostgreSQL"
  would have quietly re-run SQLite.
- Full suites: **255 passed on SQLite**, **273 passed on PostgreSQL**, zero
  failures and zero errors, plus 5 frontend tests.

## 1.0.1 — Security hardening

Audited every boundary with live probes against a running server; all eleven
findings fixed and each pinned by a regression test.

### Security

- **Unauthenticated arbitrary file read (critical).** The SPA catch-all joined
  the request path onto `web/dist` without a containment check, and Starlette
  unquotes `%2f` only *after* routing — so `GET /..%2f..%2f.env` with no token
  at all returned the real `.env`, including `BRAIN_OWNER_TOKEN`, and the live
  SQLite database was downloadable in one request. Now resolved paths must stay
  inside `dist`; anything else 404s.
- **MCP HTTP ignored the caller's identity (critical).** `mcp_http` authenticated
  the token and then discarded it, calling tool functions that hardcode owner
  scope over the default workspace. A member token read private atoms the REST
  API correctly withheld, and a token granted only to *another* workspace read
  the default one. Every MCP tool now takes an explicit `ReadScope` and the HTTP
  transport passes the resolved caller's.
- **Export bypassed the sensitivity ceiling.** `export_workspace_data` took a
  bare `workspace_id`, so a member's export contained private sources with full
  content. It now takes a `ReadScope` like every other collection read.
- **Token listing returned raw credentials**, including the owner token. The
  listing now returns a non-recoverable `principal_preview`; the raw string
  appears exactly once, in the creation response.
- **SSRF via `GET /api/v1/evaluation?jev_url=`.** A caller-named URL made the
  server issue 15 outbound POSTs anywhere, including cloud metadata. The URL now
  comes from `BRAIN_JEV_URL` config only, and the endpoint is admin-only.
- **Restore had no admin gate.** `POST /api/v1/restore` and `/restore/preview`
  accepted any member token; both now require `can_administer`.

### Bugs

- **`ask_brain` never worked.** `CitationResult.model_validate(Citation)` raised a
  `ValidationError` on every grounded answer — the flagship MCP tool returned an
  error to every caller. The existing smoke test passed because it called
  `answer_question` directly instead of the tool.
- **`usage_events` was never created on a fresh database.** `brain.usage` was
  imported lazily inside route bodies, after `lifespan`'s `create_all` had
  already run, so `/api/v1/usage`, `/usage/top`, and `/usage/unused` all returned
  HTTP 500. Now imported at module level; a fresh-interpreter test pins it, since
  pytest collection masked the bug.
- **The background worker crashed on its main path.** `_execute_tool` indexed
  `Knowledge` ORM objects as tuples (`top[0]`, `top[4]`) → `TypeError` on every
  investigate turn that actually matched something. It also filtered proposals on
  status `"pending"` when the real vocabulary is `"proposed"`, so it always
  reported zero. The duck-typed worker scope also skipped the sensitivity ladder;
  it now builds a real `ReadScope`.
- **Token `scope` was decorative.** Still true, and now documented as unenforced
  rather than silently promised — see `docs/security.md`.

### Hygiene

- `make lint` was red with 72 ruff findings (unused imports across
  decision/evaluation/routines/worker/services, unsorted import blocks, a blind
  `pytest.raises(Exception)`, a shadowed `Session`). All cleared.
- 32 new regression tests in `api/tests/test_security_regressions.py`, one per
  finding. Every fix was mechanically negated and confirmed to fail its own test.
- 221 backend tests + 5 frontend tests.

## 1.0.0 — All milestones complete

- Held-out evaluation: compare deterministic vs Jev shadow decisions.
- Hermes messaging pairing for routine digest delivery.
- Release packaging script for distribution.
- 189 backend tests + 5 frontend tests.
- All 6 milestones (M1–M6) complete.

## 0.8.0 — Daily routines, usage tracking, MCP smoke tests

- Daily routine digest: pending proposals, stale knowledge, conflicts, recent activity.
- Usage tracking: which knowledge atoms get cited and reused.
- Auto-tracking citations from chat answers.
- MCP smoke tests verifying all 5 tools for Codex/Claude/Hermes.
- 177 backend tests + 5 frontend tests.

## 0.7.0 — Critic pass and payload-bound approval cards

- Critic pass reviews proposals after extraction, flagging evidence gaps, vague language, and type mismatches.
- Critic notes displayed inline on proposal review with severity color-coding.
- Payload-bound approval cards with source excerpt, similar knowledge, and conflict signals.
- 162 backend tests + 5 frontend tests.

## 0.6.0 — Background worker, decision provider, Hermes skill

- Background worker for durable turn processing with lease-based claiming.
- Decision provider interface with deterministic and Jev shadow adapters.
- Hermes skill for one-command Brain connection via MCP.
- Turn lease columns for multi-worker coordination.
- 154 backend tests + 5 frontend tests.

## 0.5.0 — Intelligence Studio

- Interview sessions: create, add questions, submit responses, extract proposals.
- Draft builder: assemble approved knowledge into briefs/articles/agent context.
- Studio API with 13 endpoints under `/api/v1/studio/`.
- Live Studio UI replacing preview: interviews tab, drafts tab, detail views.
- 160 backend tests + 5 frontend tests.

## 0.4.1 — FTS5 search, expiring tokens, MCP HTTP, richer types

- Added SQLite FTS5 full-text search with BM25 ranking, synced after approval/supersession.
- Added scoped grants and expiring tokens with create/list/revoke API.
- Added MCP HTTP adapter with tool listing, call, and SSE endpoints.
- Added framework, evidence, story, and question proposal types.
- Improved conflict detection with same-topic/same-type matching.
- Added 21 new tests (134 backend total, 5 frontend).

## 0.4.0 — Engine, harness, workspaces, and Cloud Run deployment

- Added engine abstraction with `DeterministicEngine` (local, always available) and `SupermemoryEngine` (hosted, optional) implementations.
- Added harness layer: event intake, deterministic triage, and turn orchestration with budgets, steering, suspension, and cooperative cancellation.
- Added workspace isolation with role-based access control (`owner`, `admin`, `member`) and sensitivity scoping (`public`, `internal`, `private`).
- Added proactivity policy per channel (`off`, `mentions`, `contextual`, `proactive`).
- Added database migration support for workspace and engine-link columns.
- Added single-image Dockerfile combining API and frontend for Cloud Run.
- Added Cloud Build configs and deploy scripts for Cloud Run free tier.
- Added self-hosted LLM proxy (`engine/`) with Dockerfile and entrypoint.
- Added 7 new backend test modules covering engine, engine bridge, sensitivity, triage, turns, turns API, and workspaces (113 tests total).
- Added harness, deploy, free-hosting-plan, and supermemory-core-spec documentation.
- Expanded frontend with engine status, triage queue, turn management, and workspace views.
- Added modular CSS architecture (tokens, primitives, shell, system, views, flows, refine).

## 0.3.0 — Intelligence workspace interface

- Rebuilt the React workbench around the research-defined Inbox, Brain, Studio, Activate, Analytics, and Audit model.
- Added a judgment-first master/detail review workspace with canonical editing and exact evidence side by side.
- Added a responsive application shell, clearer knowledge pipeline, richer overview, and mobile navigation.
- Redesigned Brain search, source provenance, revision history, grounded answers, and integrity monitoring.
- Added clearly labeled Studio, Activate, and Analytics previews without presenting unfinished workflows as live.
- Added native dialog behavior, visible focus states, reduced-motion support, forced-colors support, and larger touch targets.
- Expanded frontend coverage to verify live workflows and honest preview labeling.

## 0.2.0 — Durable knowledge

- Added immutable SHA-256-addressed source versions and exact source spans.
- Added proposal-to-span evidence edges.
- Added append-only knowledge revisions and explicit supersession.
- Added stale-source and deterministic possible-conflict integrity reporting.
- Added schema-v2 backup, empty-workspace restore, and deletion previews.
- Added provenance and revision controls to the workbench.
- Added read-only MCP integrity inspection and stale/revision metadata.

## 0.1.0 — Trusted thin slice

- Added source capture, deterministic proposals, human approval, canonical search, cited answers, audit events, JSON export, React workbench, Docker Compose, CI, and read-only MCP tools.