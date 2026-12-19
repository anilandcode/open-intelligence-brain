# Threat model

What Open Brain protects, who it protects it from, and the boundaries where
trust changes. Each boundary names one regression test that fails if the
control is removed; `api/tests/test_threat_model.py` checks that every test
named here still exists. Read with [architecture](architecture.md) and the
[security baseline](security.md).

## Assets

| Asset | Why it matters |
| --- | --- |
| Canonical knowledge | Answers, agents and exports treat it as true. A forged or silently changed item misleads every reader. |
| Raw sources and source versions | Private company text, and the evidence every citation points back to. |
| Approval, revision and audit history | The record of who decided what and why. It must be append-only and attributed. |
| Credentials | Owner token, hashed API keys, human sessions, OAuth rows, provider keys in server configuration. |
| Workspace policy | Approval, sensitivity and channel settings that decide what agents may do. |
| Backups and exports | A complete copy of a workspace outside the database. |
| External accounts | Accounts that staged actions write to (posts, messages). A write cannot be recalled. |
| Agent work | Goals, runs, evidence and verification state that people rely on to decide what is done. |

## Actors

| Actor | Trust |
| --- | --- |
| Owner or admin | Trusted within their workspace. Approves knowledge, sets policy, manages credentials. |
| Member | Reads within their role's sensitivity ceiling. Cannot approve private proposals. |
| Agent credential (API key, MCP client) | Bounded by role, credential sensitivity ceiling and operation scopes. Never approves. |
| Worker process | Runs queued goals with a read-only scope. Its results need human verification. |
| Hosted model or embedding provider | Optional and off by default. Its output is untrusted text that must be checked against sources. |
| Third-party provider and the people who write its content | Untrusted. Content may contain instructions aimed at models. |
| Anonymous internet client | No access beyond health checks, public metadata and the static console. |
| Operator with host access | Fully trusted today. Database, environment and backups are readable on the host. |

## Trust boundaries

| # | Boundary | Threat | Control | Test |
| --- | --- | --- | --- | --- |
| 1 | Internet → API | Unauthenticated reads or writes | Every application route resolves a credential first | `api/tests/test_workspaces.py::test_invalid_token_is_rejected` |
| 2 | Human session ↔ machine token | One request borrowing two identities | A request may carry exactly one credential class | `api/tests/test_auth.py::test_sending_both_credentials_is_refused` |
| 3 | Workspace ↔ workspace | Reading or citing another company's data | Every read goes through a workspace-bound `ReadScope` | `api/tests/test_workspaces.py::test_sources_are_invisible_across_workspaces` |
| 4 | Role sensitivity ceiling | A member reading private records | `ReadScope` is the only way services read rows | `api/tests/test_sensitivity.py::test_read_scope_is_the_only_way_services_read_rows` |
| 5 | Agent credential ceiling | A limited key reaching beyond its ceiling | Role and credential ceilings intersect | `api/tests/test_agent_access.py::test_role_and_credential_sensitivity_ceilings_intersect` |
| 6 | Raw source → canonical knowledge | Captured text becoming "true" without review | Captures create proposals; only approval creates knowledge | `api/tests/test_approval_policy.py::test_default_policy_keeps_proposals_proposed` |
| 7 | Third-party content → review queue | Provider documents bypassing review | Connector ingest uses the normal capture path | `api/tests/test_connectors.py::test_connector_ingest_creates_proposals_never_canonical` |
| 8 | Model extraction → proposals | Invented facts presented as evidence | Each derived fact must match an exact source span | `api/tests/test_llm_engine.py::test_rejects_hallucinated_fact` |
| 9 | Model-written answer → citations | Fluent sentences the evidence does not support | Each sentence must trace to an item it cites | `api/tests/test_answers_and_eval.py::test_a_sentence_must_be_traceable_to_what_it_cites` |
| 10 | Agent turn → knowledge-writing tools | An agent approving or superseding knowledge | Turns cannot reach approve, reject or supersede | `api/tests/test_turns.py::test_a_turn_cannot_reach_the_tools_that_write_knowledge` |
| 11 | Worker result → verified | A run closing on missing or stale evidence | Verification needs the exact current revision and source | `api/tests/test_operations.py::test_worker_result_requires_verification_and_current_evidence` |
| 12 | MCP client → write tools | An agent writing without the operation scope | Hosted MCP write tools check operation scopes | `api/tests/test_scope_enforcement.py::test_hosted_mcp_write_tools_require_operation_scopes` |
| 13 | Staged action → external account | Duplicate or unapproved external writes | Actions wait for approval and execute exactly once | `api/tests/test_connections.py::test_staged_approval_executes_exactly_once` |
| 14 | Source content → history | Evidence rewritten under existing citations | New content creates a new hashed source version | `api/tests/test_intake_and_answers.py::test_new_version_only_proposes_changed_sentences` |
| 15 | Stored credentials → responses | Tokens leaking through listings | Only hashes are stored; listings show previews | `api/tests/test_credentials.py::test_listing_never_returns_raw_secret` |
| 16 | Brain → hosted AI | Source text leaving the host without consent | Hosted calls happen only when configured | `api/tests/test_llm_engine.py::test_default_env_config_makes_no_outbound_call_on_capture` |
| 17 | Backup → workspace | A restore overwriting or merging another company's data | Restore and transfer need an empty target | `api/tests/test_workspace_transfer.py::test_transfer_refuses_a_non_empty_target_and_the_same_workspace` |
| 18 | URL path → filesystem | Path traversal out of the console bundle | Resolved paths are contained in `web/dist` | `api/tests/test_security_regressions.py::test_encoded_traversal_never_serves_files_outside_dist` |
| 19 | Request → outbound URL | Server-side request forgery | Outbound destinations come from configuration only | `api/tests/test_security_regressions.py::test_jev_url_comes_from_settings` |
| 20 | Deployment configuration → public host | Booting in public with development defaults | Production settings are validated at startup | `api/tests/test_production_config.py::test_production_config_rejects_default_owner_token` |

## Boundaries the plugin foundation adds

These come with the plugin foundation (Phase 1) and gain their tests there.

| Boundary | Threat | Control |
| --- | --- | --- |
| Plugin manifest → registry | A plugin claiming tools, scopes or risk it should not have | Manifests are validated against a schema; plugins are off until an admin enables them |
| Token vault → responses and logs | Provider tokens leaking | Tokens are encrypted at rest with a server key, refreshed server-side and never returned |
| Connection → owner | One user's provider account used by another | Connections and vault entries are keyed by workspace and user |
| Registered tool → external system | Agents writing, deleting or sending without approval | Every tool declares a risk class; anything but `read` is staged for approval |
| Sync job → sources | Synced content bypassing review or overwriting evidence | Sync writes new source versions and proposals only |

## Known gaps

- Isolation is enforced in the application, not by PostgreSQL row-level security.
- Source text and the database are not encrypted at rest; the host operator can read them.
- Provider tokens for the existing connectors are passed per request and not stored.
- Prompt injection is contained by span checks and the approval gate, not detected. No test yet feeds a source written to steer a model.
- URL import has no SSRF protection because no endpoint fetches a caller-supplied URL. One must be added before such an endpoint exists.
