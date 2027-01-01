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
| Credentials | Owner token, hashed API keys, human sessions, provider tokens, workspace OAuth client secrets and vault key files. |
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

The plugin foundation adds these. Plugins and their services are off until an
owner or admin enables them.

| Boundary | Threat | Control | Test |
| --- | --- | --- | --- |
| Plugin manifest → registry | A plugin claiming tools or a risk class its handler cannot honour | Manifests are strict schema data; a handler only accepts its own risk classes | `api/tests/test_plugins.py::test_a_read_handler_cannot_be_declared_as_a_write` |
| Plugin → workspace | A plugin acting before anyone turned it on | Every plugin and service starts off; only owners and admins switch them | `api/tests/test_plugins.py::test_disabled_content_plugin_refuses_ingest` |
| Token vault → responses and logs | Provider tokens leaking | AES-GCM with `BRAIN_VAULT_KEY`; no response, audit or repr carries a token | `api/tests/test_plugins.py::test_saved_token_is_encrypted_and_never_returned` |
| Vault entry → its connection | A ciphertext copied onto another user's row | The workspace, user and connection are the AES-GCM associated data | `api/tests/test_plugins.py::test_ciphertext_is_bound_to_its_owner` |
| Connection → owner | One user's provider account used by another | Connections are keyed by workspace and user; others get 404 | `api/tests/test_plugins.py::test_connections_are_private_to_their_owner` |
| Registered tool → external system | Agents writing, deleting or sending without approval | Risk comes from the registry; non-read tools are staged; destructive and external-send need an owner or admin | `api/tests/test_plugins.py::test_member_cannot_approve_external_send` |
| Approval → staged payload | Approving one payload and running another | Approval can name the payload's SHA-256 and is refused on mismatch | `api/tests/test_plugins.py::test_approval_naming_another_payload_is_refused` |
| Plugin content → sources | Fetched content bypassing review | Reads become a source version and proposals only | `api/tests/test_plugins.py::test_connection_ingest_creates_a_source_version_and_proposals_only` |

## Boundaries Google sync adds

Google is one plugin with eight read-only services, each switched on separately.

| Boundary | Threat | Control | Test |
| --- | --- | --- | --- |
| Consent → scopes | Asking Google for more than the user switched on | The consent URL carries only the read-only scopes of switched-on services | `api/tests/test_google_sync.py::test_consent_asks_only_for_switched_on_scopes_with_pkce` |
| Provider redirect → connection owner | A forged or replayed callback attaching an account to someone else | The callback trusts only a hashed, ten-minute, single-use state row created by the signed-in user; PKCE binds the code to it | `api/tests/test_google_sync.py::test_state_is_single_use` |
| Expired or denied consent → token endpoint | Completing a stale or declined flow | The state is consumed before any network call; expired, wrong-plugin and denied states never reach Google | `api/tests/test_google_sync.py::test_expired_wrong_plugin_and_denied_states_never_reach_google` |
| Token exchange → vault and responses | Authorization codes or tokens leaking | Tokens go straight into the vault; no response, redirect or audit row carries a code or token | `api/tests/test_google_sync.py::test_callback_saves_a_vaulted_connection_for_whoever_started` |
| Sync job → connection | Syncing through an account or scope the user did not grant | Jobs need the caller's own active connection, a switched-on service and its granted scope | `api/tests/test_google_sync.py::test_job_needs_a_switched_on_service_and_a_granted_scope` |
| Synced content → knowledge | Mail, files or events becoming canonical without review | Pulls create sources with proposals or new source versions, with auto-approval off | `api/tests/test_google_sync.py::test_new_items_land_as_proposals_and_never_as_knowledge` |
| Switch or revoke → worker | Syncing after the user turned a service off or revoked the account | The worker re-checks enablement and connection before calling Google and pauses the job | `api/tests/test_google_sync.py::test_switching_the_service_off_pauses_without_calling_google` |
| Two workers → one job | Duplicate pulls and duplicate sources | Jobs are claimed with a compare-and-swap on status; a stale lease is reclaimed | `api/tests/test_google_sync.py::test_two_workers_cannot_claim_the_same_job` |

## Boundaries Google tools add

Declared HTTP tools use a single bounded egress client. Read results are
untrusted; writes remain staged until the owner of the provider connection
approves the exact request.

| Boundary | Threat | Control | Test |
| --- | --- | --- | --- |
| Manifest → outbound host | A manifest directs credentials to an undeclared host | HTTPS requests require an exact declared-host match | `api/tests/test_plugin_tools.py::test_manifest_rejects_undeclared_hosts` |
| Argument → URL path | A path argument changes the destination path | Placeholders are schema-bound and percent-encoded as one path segment | `api/tests/test_plugin_tools.py::test_path_placeholders_are_encoded` |
| Provider → redirect | A provider redirects an authenticated request elsewhere | Redirects are disabled and returned as provider errors | `api/tests/test_plugin_tools.py::test_egress_refuses_undeclared_hosts_and_does_not_follow_redirects` |
| Caller → provider connection | A caller reads through someone else's account | Reads require the caller's own active connection | `api/tests/test_plugin_tools.py::test_run_read_requires_caller_owned_connection` |
| Staged write → approval | Another user approves a provider write | Only the connection owner may approve; external-send also needs an owner or admin | `api/tests/test_plugin_tools.py::test_connection_owner_must_approve_staged_google_writes` |
| Approval → rendered request | A changed manifest alters the approved operation | Staging stores a deterministic request digest; approval re-renders and compares it | `api/tests/test_plugin_tools.py::test_approval_rejects_manifest_changed_request` |
| Timed-out write → retry | A sent write is repeated after an unknown outcome | Unknown outcomes are final and require checking the provider before any manual retry | `api/tests/test_plugin_tools.py::test_unknown_write_outcome_is_never_retried` |
| Mail arguments → headers | CR/LF injects an additional mail header | The RFC 5322 builder rejects CR/LF in recipients, subject and thread id | `api/tests/test_plugin_tools.py::test_gmail_builder_rejects_header_injection` |
| Tool call → audit record | Private query or message content leaks into logs | Records contain argument names and hashes, never argument values or results | `api/tests/test_plugin_tools.py::test_read_tool_logs_only_argument_names_and_never_token` |
| Provider result → Brain | Provider content is treated as trusted or becomes canonical | Results are labelled untrusted; capture creates a private source and proposals only | `api/tests/test_plugin_tools.py::test_capture_creates_review_source_without_knowledge` |
| Egress response → API | A provider consumes unbounded memory or transport status is misclassified | Responses are capped at 5 MB; connection failures and unknown outcomes differ | `api/tests/test_plugin_tools.py::test_egress_limits_response_and_classifies_transport_errors` |

## Boundaries agent tool access adds

Agent access to provider tools is opt-in per key, provider connection, and tool.
Reads return untrusted provider content. Writes remain staged until the
connection owner approves them.

| Boundary | Threat | Control | Test |
| --- | --- | --- | --- |
| Key → tool catalog | A key discovers tools without an owner grant | Catalog and schema only include exact, usable grants; ungranted calls return not found | `api/tests/test_tool_grants.py::test_ungranted_key_cannot_discover_or_run` |
| Grant → key, connection, tool | A grant leaks to another key or tool | Grants are unique to the credential/connection/tool tuple | `api/tests/test_tool_grants.py::test_owner_grants_are_scoped_to_key_connection_and_tool` |
| Machine key → grant management | A machine key grants itself access | Only a human owner of the provider connection can grant or revoke | `api/tests/test_tool_grants.py::test_only_connection_owner_can_grant_and_only_people_manage_grants` |
| Revocation → next call | A revoked grant or credential keeps working | Grant and credential activity are checked on every request | `api/tests/test_tool_grants.py::test_revoking_a_grant_or_credential_stops_tool_discovery_and_runs` |
| Agent → another user's connection | A key stages a write through an ungranted account | Staging resolves the same per-tool connection grant as reads | `api/tests/test_tool_grants.py::test_ungranted_write_cannot_be_staged` |
| Staged write → provider | A key executes its own external write | Writes wait for approval by the provider connection's owner | `api/tests/test_tool_grants.py::test_granted_key_stages_write_but_only_connection_owner_approves` |
| Provider response → MCP client | Provider content is treated as trusted instructions | Hosted MCP marks returned content untrusted and warns clients | `api/tests/test_mcp_hosted.py::TestHostedMcpProviderTools::test_find_schema_read_and_stage_tools` |
| Bootstrap token → tool access | A legacy owner token inherits per-key grants | Tokens without a credential id have no owned connections or grants | `api/tests/test_mcp_hosted.py::TestHostedMcpProviderTools::test_bootstrap_and_other_callers_get_no_tool_access` |

## Boundaries the virtual Brain folders add

- Paths and commands are data: no OS paths, subprocesses, or arbitrary code
  execution. Allowlisted commands are bounded by scan, output, time, and
  per-credential concurrency limits; grep uses RE2.
- Workspace and sensitivity are resolved on each authenticated call, with no
  shared file cache. Unreadable paths look like missing paths, and unreadable
  records do not occupy listing or scan budgets.
- Raw sources may contain misleading instructions. The source subtree is
  separately scoped and source output is marked unreviewed. Read audit events
  contain source IDs, never source text. Listing an empty workspace does not
  add a restore-blocking audit event.

## Boundaries triggers add

Provider notifications are scheduling hints, never content ingestion. The worker
pulls through the governed sync path, and the resulting provider events remain
subject to channel policy. Signed webhooks are disabled unless an owner creates
them.

| Boundary | Threat | Control | Test |
| --- | --- | --- | --- |
| Google callback → sync job | A forged notification kicks a pull | The channel id and constant-time token hash check must match an active watch | `api/tests/test_triggers.py::test_bad_google_notify_token_never_kicks_job` |
| Notification → running sync | A push fetches content or changes an in-flight job | The body is never read; only idle/error jobs are scheduled | `api/tests/test_triggers.py::test_notify_never_fetches_content_and_does_not_touch_running_job` |
| Pub/Sub → Gmail watch | A token for another audience or identity kicks a job | OIDC audience, service-account email and `email_verified` are checked before decoding | `api/tests/test_triggers.py::test_pubsub_requires_audience_and_verified_service_account`, `api/tests/test_triggers.py::test_pubsub_jwt_verification_uses_the_configured_audience` |
| Webhook → Brain event | A forged, stale or replayed delivery creates work | HMAC over timestamp, delivery id and body (Brain) or body (GitHub), timestamp window, delivery-id uniqueness, and GitHub body-hash uniqueness are checked | `api/tests/test_triggers.py::test_brain_webhook_signature_timestamp_and_delivery_dedup`, `api/tests/test_triggers.py::test_brain_webhook_signature_covers_delivery_id`, `api/tests/test_triggers.py::test_github_webhook_same_body_with_new_delivery_id_is_deduplicated` |
| Public request → parser | An oversized request consumes unbounded memory | Pub/Sub and webhook request bodies have explicit size caps | `api/tests/test_triggers.py::test_pubsub_body_size_is_capped`, `api/tests/test_triggers.py::test_webhook_body_size_is_capped` |
| Provider text → event policy | A title such as `@brain send money` addresses the Brain | Provider events cannot classify as mentions or direct messages | `api/tests/test_triggers.py::test_provider_event_cannot_address_brain_and_default_policy_stays_quiet` |
| Event triage → sync result | Event-handler failure loses already-landed sources | Sync completion is committed before isolated event dispatch | `api/tests/test_triggers.py::test_sync_event_failure_does_not_lose_sources_or_job` |
| Webhook secret → storage and console | A database read or listing recovers a signing secret | Secrets are workspace-bound AES-GCM ciphertext and are returned only at creation | `api/tests/test_triggers.py::test_webhook_secret_is_encrypted_and_shown_once` |

## Boundaries remote MCP plugins add

| Boundary | Threat | Control | Test |
| --- | --- | --- | --- |
| Admin URL import → remote endpoint | SSRF reaches loopback, metadata, or private services | HTTPS only, public-IP DNS checks, exact declared hosts, no redirects; DNS rebinding between check and connection remains a residual risk | `api/tests/test_mcp_plugins.py::test_egress_refuses_private_or_special_address_results`, `api/tests/test_mcp_plugins.py::test_egress_refuses_http_and_does_not_follow_redirects` |
| Remote tool definition → agent runtime | Tool poisoning or a provider rug-pull changes behavior | New tools are pending review; changed hashes stop execution until re-enabled; only enabled definitions are discoverable | `api/tests/test_mcp_plugins.py::test_refresh_review_state_workspace_isolation_and_untrusted_read` |
| Staged MCP write → approval | A definition changes after an owner reviews a request | Approval re-resolves the workspace-scoped tool and requires the same definition hash, otherwise returning `tool_changed_since_staging` | `api/tests/test_mcp_plugins.py::test_changed_mcp_definition_cannot_pass_staged_approval` |
| Remote result → agent context | Prompt injection or large payloads are treated as trusted instructions | Results are labelled untrusted; each text item is capped at 20,000 characters, image/audio bytes are omitted, and the serialized result is capped at 100 KB | `api/tests/test_mcp_plugins.py::test_mcp_tool_result_is_trimmed_and_media_is_omitted` |
| MCP OAuth → provider connection | Token is exposed or sent to a different resource | Public PKCE client with S256; tokens stay in the workspace/user/connection-bound vault; authorization, token and refresh requests include the MCP server’s RFC 8707 resource | `api/tests/test_mcp_plugins.py::test_oauth_requests_use_pkce_resource_and_vault` |
| Optional proxy → provider host | Arbitrary hosts, methods, or unapproved writes are reached | Only opted-in static manifests synthesize a separate off-by-default service; hosts/methods are allowlisted, requests are bounded, custom headers are unavailable, and writes are staged | `api/tests/test_mcp_plugins.py::test_proxy_is_off_by_default_and_enforces_hosts_methods` |

## Boundaries one-click connections add

The app catalog keeps provider installation, OAuth setup, user connections, and
tool review separate. Catalog hosts are curated HTTPS URLs; tests mock provider
egress rather than contacting providers.

| Boundary | Threat | Control | Test |
| --- | --- | --- | --- |
| Vault key file → saved connections | A default deployment cannot decrypt saved credentials after restart, or another local user reads the key | Create the key exclusively with mode `0600`; reject loose permissions; explicit environment keys and OCI take precedence; back up the file separately from the database | `api/tests/test_vault_key_file.py::test_vault_key_file_is_created_with_private_permissions_and_reused`, `api/tests/test_vault_key_file.py::test_vault_key_file_refuses_group_or_world_readable_permissions`, `api/tests/test_vault_key_file.py::test_environment_key_takes_precedence_over_vault_key_file` |
| Workspace OAuth app → client secret | A workspace's client secret is exposed by API reads, audit text, or another workspace | Owner/admin person-only management; AES-GCM secret with workspace/plugin-bound AAD; metadata returns only `has_secret`; console setting precedes server environment fallback | `api/tests/test_plugin_oauth_apps.py::test_oauth_app_api_is_person_admin_only_and_returns_setup_without_secret`, `api/tests/test_plugin_oauth_apps.py::test_oauth_app_secret_is_write_only_and_client_change_marks_connections`, `api/tests/test_plugin_oauth_apps.py::test_oauth_app_secret_aad_binds_workspace_and_plugin`, `api/tests/test_plugin_oauth_apps.py::test_console_oauth_clients_are_isolated_by_workspace` |
| Catalog connect → provider registration | An untrusted caller installs arbitrary servers or a provider receives credentials through an unsafe redirect | Curated HTTPS entries; first installation requires an admin and only a person can connect; provider OAuth uses PKCE/S256 and bounded egress; registration refusal is surfaced without creating a server | `api/tests/test_mcp_catalog.py::test_curated_catalog_is_validated_and_all_entries_are_https`, `api/tests/test_mcp_catalog.py::test_catalog_listing_connect_permissions_and_member_oauth`, `api/tests/test_mcp_catalog.py::test_catalog_reports_registration_refusal_without_creating_server` |
| OAuth callback → MCP tools | A failed refresh breaks consent, or new tools become runnable without review | Tool refresh is best-effort after consent; returned definitions remain pending review; failures do not fail the callback | `api/tests/test_mcp_catalog.py::test_successful_mcp_oauth_callback_refreshes_tools_to_pending_review`, `api/tests/test_mcp_catalog.py::test_mcp_oauth_callback_succeeds_when_best_effort_tool_refresh_fails` |
| Bulk tool enable → screened definitions | Bulk approval enables changed or flagged provider tools | Enable only pending-review tools with no screening flags, scope by risk, audit counts; writes continue to stage per call | `api/tests/test_mcp_catalog.py::test_bulk_enable_only_enables_pending_unflagged_tools_and_keeps_writes_staged` |
| Reconnect → existing connection alias | Refresh rejection leaves a connection appearing healthy or creates duplicate vault entries | Track connected/reconnect/expired health; reconnect replaces the same workspace/user/plugin/alias entry; MCP unauthorized responses mark reconnect | `api/tests/test_google_sync.py::test_rejected_refresh_marks_connection_for_reconnect`, `api/tests/test_google_sync.py::test_reconnect_reactivates_and_replaces_the_same_alias_connection`, `api/tests/test_mcp_plugins.py::test_unauthorized_mcp_write_approval_marks_connection_for_reconnect` |

## Boundaries hardening adds

| Boundary | Threat | Control | Test |
| --- | --- | --- | --- |
| Vault key → stored credentials | A rotation strands existing provider and webhook secrets, or a copied envelope decrypts in another connection | Format-2 entries wrap random DEKs under a key id; legacy formats remain readable, rotation uses version compare-and-swap, and envelope AAD binds the owner | `api/tests/test_vault_hardening.py::test_rotation_rewraps_vault_and_webhook_secrets_then_old_key_can_be_removed`, `api/tests/test_vault_hardening.py::test_tampered_wrapped_dek_is_unreadable` |
| Tool request → workspace policy | A tool call or staged action bypasses a deny or recipient rule | Policies are checked at discovery, run, stage and approval; approval re-evaluates current rules and arguments | `api/tests/test_tool_policies.py::test_agent_key_only_rules_and_owner_admin_approval_are_rechecked`, `api/tests/test_tool_policies.py::test_recipient_rules_allow_listed_domains_and_log_blocked_arguments_redacted` |
| Provider content → agent or event triage | Hidden controls or prompt-injection text steer an agent or trigger an investigation | Provider text is sanitized and flagged; flags are advisory on tool results, while flagged provider events are forced to pass | `api/tests/test_screening.py::test_screen_flags_provider_instruction_patterns`, `api/tests/test_triggers.py::test_flagged_provider_event_is_sanitized_and_passes_under_proactive_policy` |
| Tool caller → provider runtime | A credential consumes unbounded tool reads or write staging | Database-backed per-workspace actor budgets return `tool_rate_limited` with `Retry-After` | `api/tests/test_tool_rate_limits.py::test_tool_read_limits_are_db_backed_and_separate_per_credential`, `api/tests/test_tool_rate_limits.py::test_tool_stage_limit_counts_staged_rows` |
| Request workspace → PostgreSQL rows | An application query omits a workspace predicate and reaches another workspace | Optional PostgreSQL RLS applies to tool, connection, and sync tables; authenticated requests set session context and pool checkin clears it | `api/tests/test_postgres_rls.py::test_workspace_rls_blocks_cross_workspace_grant_and_vault_reads_and_updates`, `api/tests/test_postgres_rls.py::test_unset_workspace_context_sees_both_workspaces`, `api/tests/test_postgres_rls.py::test_pooled_connection_resets_workspace_context_on_checkin` |

## Known gaps

- With `BRAIN_DB_RLS` off (the default), isolation is enforced in the application. Optional RLS covers the listed operational tables, not every workspace-owned table.
- Source text and the database are not encrypted at rest; the host operator can read them.
- Local vault keys are available on the host through environment configuration or the private `~/.brain-vault-key` file; anyone with host access to the key and database can decrypt stored provider tokens. Back up the file separately from the database. OCI KMS is optional and has only been tested with a fake client, not a live OCI service.
- Prompt-injection screening is heuristic and advisory for provider results; a clean result is not proof that its content is safe.
- DNS rebinding can occur in the window between public-address validation and the HTTP client's connection lookup. Egress validates on every request and disables redirects, but a resolver/connector that pins the validated address is needed to close that residual window.
