/**
 * Open Intelligence Brain TypeScript SDK.
 *
 * Official TypeScript client with bi-temporal search, exact span verification,
 * and Fast Review batch governance.
 */

export interface BrainClientOptions {
  baseUrl?: string;
  apiKey?: string;
  session?: string;
  workspaceId?: string;
  fetch?: typeof globalThis.fetch;
}

export interface Source {
  id: string;
  workspace_id: string;
  title: string;
  kind: string;
  sensitivity: string;
  current_version: number;
  created_at: string;
}

export interface Proposal {
  id: string;
  workspace_id: string;
  source_id: string;
  type: string;
  statement: string;
  rationale: string;
  source_excerpt: string;
  status: string;
  conflict_with_id?: string | null;
  conflict_note?: string | null;
  summary?: string;
  tags?: string;
  created_at: string;
}

export interface Knowledge {
  id: string;
  workspace_id?: string;
  proposal_id: string;
  source_id: string;
  type: string;
  statement: string;
  rationale: string;
  source_excerpt: string;
  revision_id?: string | null;
  source_version_id?: string | null;
  source_span_id?: string | null;
  span_start?: number | null;
  span_end?: number | null;
  status: string;
  version: number;
  valid_from: string | null;
  valid_to?: string | null;
  superseded_by?: string | null;
  approved_at: string;
  as_of?: string | null;
}

export interface Citation {
  knowledge_id: string;
  source_id: string;
  source_title: string;
  excerpt: string;
}

export interface ChatResult {
  answer: string;
  citations: Citation[];
  grounded: boolean;
}

export interface BatchApprovalResult {
  approved_count: number;
  knowledge_ids: string[];
  failed_ids: string[];
}

export interface BatchRejectResult {
  declined_count: number;
  declined_ids: string[];
}

export interface DeletionPreview {
  source_id: string;
  source_title: string;
  canonical_items: number;
  knowledge_revisions: number;
  proposals: number;
  source_versions: number;
  blocked: boolean;
  reason: string;
}

export interface DeletionResult {
  source_id: string;
  deleted: boolean;
  versions_deleted: number;
  spans_deleted: number;
  proposals_deleted: number;
  detail: string;
}

export type JobSensitivity = "public" | "internal" | "private";
export type JobStatus = "active" | "paused" | "completed" | "canceled";
export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };

export interface Job {
  id: string;
  workspace_id: string;
  title: string;
  goal: string;
  status: JobStatus;
  sensitivity: JobSensitivity;
  capture_transcripts: boolean;
  version: number;
  created_by_client: string;
  created_by_actor: string;
  last_client: string;
  last_actor: string;
  created_at: string;
  updated_at: string;
}

export interface JobCreate {
  title: string;
  goal: string;
  client?: string;
  sensitivity?: JobSensitivity;
  capture_transcripts?: boolean;
}

export interface JobCheckpointState {
  next_steps: string[];
  decisions: string[];
  open_questions: string[];
  unreviewed_drafts: string[];
  metadata: Record<string, JsonValue>;
}

export interface JobArtifactCreate {
  kind: string;
  title: string;
  content?: string;
  uri?: string | null;
  sensitivity?: JobSensitivity;
}

export interface JobCheckpointCreate extends Partial<JobCheckpointState> {
  expected_version: number;
  summary: string;
  client?: string;
  status?: JobStatus;
  artifacts?: JobArtifactCreate[];
}

export interface JobCheckpoint extends JobCheckpointState {
  id: string;
  job_id: string;
  version: number;
  client: string;
  actor: string;
  summary: string;
  created_at: string;
}

export interface JobArtifact extends Required<JobArtifactCreate> {
  id: string;
  job_id: string;
  checkpoint_version: number | null;
  client: string;
  actor: string;
  created_at: string;
}

export interface JobDetail {
  job: Job;
  latest_checkpoint: JobCheckpoint | null;
  artifacts: JobArtifact[];
}

export interface JobResumeOptions {
  limit?: number;
  max_chars?: number;
  client?: string;
}

export type TimelineEventType = "job_created" | "checkpoint" | "handoff" | "source" | "transcript" | "approval" | "turn" | "tool_call";
export interface TimelineOptions {
  job_id?: string;
  clock?: "occurred_at" | "recorded_at";
  event_type?: TimelineEventType;
  since?: string | Date;
  until?: string | Date;
  limit?: number;
}
export interface TimelineEvent {
  id: string;
  job_id: string | null;
  event_type: TimelineEventType;
  occurred_at: string;
  recorded_at: string;
  sensitivity: JobSensitivity;
  actor: string;
  client: string | null;
  summary: string;
  source_id: string | null;
  source_version_id: string | null;
  source_span_id: string | null;
  source_excerpt: string | null;
  span_start: number | null;
  span_end: number | null;
  knowledge_id: string | null;
  revision_id: string | null;
}

interface JobCaptureOptions {
  title: string;
  content: string;
  sensitivity?: JobSensitivity;
  client?: string;
  occurred_at?: string | Date | null;
}

export interface JobSourceCapture extends JobCaptureOptions {
  kind?: "note" | "research" | "interview" | "decision" | "document";
}

export interface TranscriptCapture extends JobCaptureOptions {
  kind?: "transcript";
  retention_days?: number;
}

export interface BrainStatus {
  sources: number;
  proposals: number;
  canonical: number;
  pending_reviews: number;
  active_canonical: number;
  proposals_by_status: Record<"proposed" | "approved" | "rejected", number>;
}

export interface Overview extends BrainStatus {
  recent_activity: Array<{ id: string; action: string; detail: string; created_at: string }>;
  engine: { name: string; available: boolean; detail: string; container_tag: string; degraded: boolean };
  legacy_read_access_count?: number | null;
}

export interface CapturedSource {
  source_id: string;
}

export interface JobCanonicalKnowledge {
  knowledge_id: string;
  type: string;
  statement: string;
  rationale: string;
  source_id: string;
  source_title: string;
  source_excerpt: string;
  revision_count: number;
  stale: boolean;
  inferred: boolean;
  valid_from: string | null;
  valid_to: string | null;
  superseded_by: string | null;
  tags: string[];
  entities: string[];
  as_of: string | null;
  due_for_review: boolean;
  expired: boolean;
  relevance_score?: number | null;
}

export interface JobOwnerProfileEntry {
  text: string;
  knowledge_id: string;
  source_id: string;
  source_title: string;
  type: string;
  sensitivity: JobSensitivity;
  approved_at: string;
  expires_at: string | null;
}

export interface JobOwnerProfile {
  workspace_id: string;
  owner_key: string;
  user_id: string | null;
  static: JobOwnerProfileEntry[];
  dynamic: JobOwnerProfileEntry[];
  total_items: number;
  version: number;
  generator: string;
  built_at: string;
}

export interface JobResume extends JobDetail {
  canonical_knowledge: JobCanonicalKnowledge[];
  owner_profile: JobOwnerProfile | null;
  unreviewed_drafts: string[];
  brief: string;
}

export type ToolRisk = "read" | "write" | "destructive" | "external-send";

export interface PluginService {
  id: string;
  name: string;
  scopes: string[];
  enabled: boolean;
}

export interface PluginTool {
  name: string;
  description: string;
  risk: ToolRisk;
  service: string;
  handler: string;
  input_schema: Record<string, unknown>;
  runnable: boolean;
}

export interface Plugin {
  id: string;
  name: string;
  version: string;
  description: string;
  auth_type: "none" | "token" | "oauth2" | "oauth" | "bridge";
  enabled: boolean;
  can_ingest: boolean;
  can_sync: boolean;
  oauth_ready: boolean;
  gmail_push_ready: boolean;
  services: PluginService[];
  tools: PluginTool[];
}

export interface PluginConnection {
  id: string;
  plugin_id: string;
  alias: string;
  status: string;
  scopes: string[];
  account_label: string;
  credential_state: "stored" | "expired" | "none";
  health: "connected" | "needs_reconnect" | "expired";
  expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export type AgentKey = "researcher" | "summarizer" | "verifier";
export type AgentRunStatus = "pending" | "running" | "completed" | "failed" | "cancelled" | "skipped";

export interface AgentDefinition {
  key: AgentKey;
  version: number;
  name: string;
  description: string;
  builtin: boolean;
  enabled: boolean;
  capabilities: string[];
  tool_classes: string[];
  forbidden_tool_classes: string[];
  max_sensitivity: JobSensitivity;
  step_budget: number;
  requires: string[];
  /** Whether outside workers may run this agent's step. Never true for the Verifier. */
  external_allowed: boolean;
}

export interface AgentDefinitionUpdate {
  enabled?: boolean | null;
  external_allowed?: boolean | null;
  max_sensitivity?: JobSensitivity | null;
}

export interface AgentRunCreate {
  job_id: string;
  /** Defaults to the job goal. */
  question?: string | null;
  agent?: "auto" | "pipeline" | AgentKey;
  client?: string;
  /** Repeating a key returns the same run instead of starting another. */
  idempotency_key?: string | null;
  step_budget?: number;
  time_budget_seconds?: number;
  spend_budget?: number;
  fanout_budget?: number;
  max_attempts?: number;
  /** Offer these agents' steps to outside workers instead of running them built in. */
  external_agents?: ExternalAgentKey[];
  /** Reserve the offered steps for workers that claim with this client label. */
  external_client?: string | null;
  /** Fall back to the built-in agent when nobody claims a step in this time. */
  external_claim_timeout_seconds?: number | null;
  /** How many independent sub-runs may execute at once (default 4). */
  parallelism?: number;
}

export type ExternalAgentKey = "researcher" | "summarizer";

export interface AgentWorkClaim {
  /** A stable name for this worker; shown on the run as `ext:<worker_id>`. */
  worker_id: string;
  client?: string;
  agents?: ExternalAgentKey[];
  job_id?: string;
  run_id?: string;
  lease_seconds?: number;
}

export interface AgentWorkCandidate {
  question: string;
  knowledge_id: string;
  statement: string;
  source_id: string;
  source_title: string;
  excerpt: string;
}

export interface AgentWorkItem {
  work_id: string;
  run_id: string;
  job_id: string;
  job_title: string;
  agent: ExternalAgentKey;
  agent_version: number;
  question: string;
  attempt: number;
  max_attempts: number;
  /** Shown once. Send it with every heartbeat and with the result. */
  lease_token: string;
  lease_expires_at: string;
  heartbeat_seconds: number;
  deadline: string;
  step_budget: number;
  spend_budget: number;
  max_sensitivity: JobSensitivity;
  instructions: string;
  result_shape: Record<string, unknown>;
  inputs: Record<string, unknown>;
  candidates: AgentWorkCandidate[];
}

export interface AgentWorkClaimResponse {
  work: AgentWorkItem | null;
  offered: number;
}

export interface AgentWorkOffer {
  work_id: string;
  run_id: string;
  job_id: string;
  agent: string;
  question: string;
  state: "offered" | "claimed";
  assigned_client: string | null;
  worker: string | null;
  attempt_count: number;
  max_attempts: number;
  offered_at: string | null;
  lease_expires_at: string | null;
  heartbeat_at: string | null;
  progress: string;
}

export interface AgentWorkHeartbeat {
  lease_token: string;
  progress?: string;
  lease_seconds?: number;
}

export interface AgentWorkLease {
  work_id: string;
  status: string;
  lease_expires_at: string | null;
  /** When the run's time budget ends. */
  deadline: string | null;
}

export interface AgentWorkOutput {
  /** Researcher: which candidate knowledge answers each sub-question. */
  findings?: { question: string; knowledge_ids: string[] }[];
  /** Summarizer: claims, each citing evidence the Researcher found. */
  claims?: { text: string; knowledge_ids: string[] }[];
  open_questions?: string[];
}

export interface AgentWorkResult {
  lease_token: string;
  status?: "completed" | "failed";
  output?: AgentWorkOutput;
  error?: string;
  steps?: { tool: string; summary: string; cost?: number }[];
}

export interface AgentWorkResultResponse {
  work_id: string;
  run_id: string;
  status: string;
  reason: string;
  /** True when this result was already recorded; nothing changed. */
  duplicate: boolean;
  /** Citations and claims the run's scope did not allow. */
  dropped: string[];
}

export interface AgentRunStep {
  tool: string;
  summary: string;
  cost: number;
}

export interface AgentRunAttempt {
  number: number;
  worker_id: string;
  status: string;
  detail: string;
  steps: AgentRunStep[];
  started_at: string;
  finished_at: string | null;
}

export interface AgentRunRouting {
  requested?: string;
  plan?: string[];
  reason?: string;
  fallbacks?: string[];
  [key: string]: unknown;
}

export interface AgentRun {
  id: string;
  job_id: string;
  parent_run_id: string | null;
  ordinal: number;
  agent_key: string;
  agent_version: number;
  status: AgentRunStatus;
  stop_reason: string;
  question: string;
  max_sensitivity: JobSensitivity;
  requested_by: string;
  client: string;
  step_budget: number;
  steps_used: number;
  time_budget_seconds: number;
  spend_budget: number;
  spend_used: number;
  fanout_budget: number;
  max_attempts: number;
  attempt_count: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  routing: AgentRunRouting;
  /** Unreviewed agent output. Never canonical knowledge. */
  output: Record<string, unknown>;
  attempts: AgentRunAttempt[];
  children: AgentRun[];
  /** 1 for an agent step, 2 for a sub-run that step fanned out to. */
  depth?: number;
  /** "external" when the step is offered to or was done by an outside worker. */
  executor?: "builtin" | "external";
  assigned_client?: string | null;
  leased_by?: string | null;
  heartbeat_at?: string | null;
  /** Set once the run reached this step and outside workers can claim it. */
  offered_at?: string | null;
  progress?: string;
  parallelism?: number;
}

export interface AgentRunDelivery {
  tool_name: string;
  account_alias?: string;
  connection_id?: string | null;
  payload?: Record<string, unknown>;
  /** Payload field that receives the verified draft. Defaults to "text". */
  draft_field?: string;
}

export interface SyncJob {
  id: string;
  connection_id: string;
  plugin_id: string;
  service: string;
  status: string;
  sensitivity: string;
  interval_minutes: number;
  items_synced: number;
  last_run_at: string | null;
  next_run_at: string | null;
  last_error: string;
  created_at: string;
  push: { status: string; expires_at: string } | null;
}

export interface WatchChannel {
  id: string;
  sync_job_id: string;
  connection_id: string;
  service: string;
  status: string;
  expires_at: string;
  error: string;
  last_notified_at: string | null;
  created_at: string;
}

export interface ToolConnection {
  id: string;
  alias: string;
  account_label: string;
}

export interface ToolCatalogItem {
  name: string;
  description: string;
  plugin_id: string;
  service: string;
  risk: ToolRisk;
  needs_approval: boolean;
  connections: ToolConnection[];
  policy_notes: string[];
}

export interface ToolDetail extends ToolCatalogItem {
  input_schema: Record<string, unknown>;
}

export interface ToolRunResult {
  tool: string;
  untrusted: boolean;
  data: Record<string, unknown>;
  truncated: boolean;
  screening: { flags: string[] };
  source_id: string | null;
}

export interface ToolCall {
  id: string;
  plugin_id: string;
  tool_name: string;
  risk: ToolRisk;
  connection_id: string;
  staged_action_id: string;
  status: string;
  http_status: number | null;
  error: string;
  duration_ms: number;
  created_at: string;
}

export interface StagedAction {
  id: string;
  created_by_kind: string;
  tool_name: string;
  plugin_id: string;
  risk: ToolRisk | "";
  payload_sha256: string;
  connection_id: string;
  account_alias: string;
  payload: Record<string, unknown>;
  status: string;
  result_urn: string;
  error: string;
  created_at: string;
  decided_at: string | null;
}

export interface ToolGrant {
  id: string;
  credential_id: string;
  credential_name: string;
  connection_id: string;
  connection_alias: string;
  tool_name: string;
  created_at: string;
  revoked_at: string | null;
}

export type WebhookFormat = "brain" | "github";

export interface WebhookTrigger {
  id: string;
  name: string;
  channel: string;
  format: WebhookFormat;
  status: string;
  last_event_at: string | null;
  created_at: string;
}

export interface CreatedWebhook extends WebhookTrigger {
  url: string;
  secret: string;
}

export type McpToolStatus =
  | "pending_review"
  | "enabled"
  | "disabled"
  | "changed";

export interface McpServerTool {
  id: string;
  remote_name: string;
  name: string;
  description: string;
  screening_flags?: string[];
  risk: ToolRisk;
  risk_source: "annotation" | "default" | "admin";
  status: McpToolStatus;
  definition_sha256: string;
}

export interface McpServer {
  id: string;
  plugin_id: string;
  slug: string;
  name: string;
  url: string;
  host: string;
  auth_type: "none" | "token" | "oauth";
  status: "active" | "disabled";
  created_at: string;
  tools_refreshed_at: string | null;
  tools: McpServerTool[];
}

export interface McpCatalogEntry {
  slug: string;
  name: string;
  url: string;
  category: string;
  description: string;
  docs_url: string;
  installed_server_id: string | null;
  installed_server_name: string | null;
  installed_server_url: string | null;
  installed_server_auth_type: "none" | "token" | "oauth" | null;
  connection_health: "connected" | "needs_reconnect" | "expired" | "not_connected";
}

export interface McpCatalog {
  entries: McpCatalogEntry[];
}

export interface McpCatalogConnectResult {
  authorization_url: string;
  server_id: string;
}

export interface PluginOAuthAppSetup {
  console_url: string;
  steps: string[];
  links: { label: string; url: string }[];
  apis: string[];
}

export interface PluginOAuthApp {
  source: "console" | "server" | "none";
  client_id: string | null;
  has_secret: boolean;
  redirect_uri: string;
  scopes: string[];
  setup: PluginOAuthAppSetup | null;
}

export interface McpServerToolsEnableResult {
  scope: "read" | "all";
  enabled: number;
  skipped_screened: number;
  skipped_out_of_scope: number;
  skipped_changed: number;
}

export interface ToolPolicy {
  id: string;
  name: string;
  tool_pattern: string;
  effect: "deny" | "owner_admin_approval";
  recipient_domains: string[] | null;
  applies_to: "all" | "agent_keys";
  enabled: boolean;
  created_by: string;
  created_at: string;
}

export interface ToolPolicyCreate {
  name: string;
  tool_pattern: string;
  effect: ToolPolicy["effect"];
  recipient_domains?: string[] | null;
  applies_to?: ToolPolicy["applies_to"];
  enabled?: boolean;
}

export interface VaultStatus {
  active_kid: string | null;
  keys: string[];
  entries_by_kid: Record<string, number>;
  legacy_entries: number;
  key_source: "env" | "file" | "oci" | "none";
  key_file_path?: string;
}

export class BrainClient {
  private readonly baseUrl: string;
  private readonly apiKey?: string;
  private readonly session?: string;
  private readonly workspaceId?: string;
  private readonly fetchFn: typeof globalThis.fetch;

  constructor(options: BrainClientOptions = {}) {
    if (options.apiKey !== undefined && options.session !== undefined) {
      throw new Error("apiKey and session are mutually exclusive");
    }
    this.baseUrl = (options.baseUrl ?? "http://localhost:8000").replace(/\/+$/, "");
    this.apiKey = options.apiKey;
    this.session = options.session;
    this.workspaceId = options.workspaceId;
    this.fetchFn = options.fetch ?? globalThis.fetch.bind(globalThis);
  }

  private async request<T>(method: string, path: string, body?: unknown, params?: Record<string, string | number | boolean | undefined>): Promise<T> {
    let url = `${this.baseUrl}${path}`;
    if (params) {
      const searchParams = new URLSearchParams();
      for (const [k, v] of Object.entries(params)) {
        if (v !== undefined) searchParams.append(k, String(v));
      }
      const qs = searchParams.toString();
      if (qs) url += `?${qs}`;
    }

    const headers: Record<string, string> = {
      "Accept": "application/json",
      "User-Agent": "@openbrain/sdk/2.0.0",
    };
    if (this.session) {
      headers["X-Brain-Session"] = this.session;
    } else if (this.apiKey) {
      headers["X-Brain-Token"] = this.apiKey;
    }
    if (this.workspaceId) {
      headers["X-Brain-Workspace"] = this.workspaceId;
    }
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }

    const res = await this.fetchFn(url, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });

    if (!res.ok) {
      const text = await res.text().catch(() => "");
      throw new Error(`OpenBrain API error (${res.status}): ${text}`);
    }

    if (res.status === 204) return null as T;
    return res.json() as Promise<T>;
  }

  /** Return workspace counts and activity visible to this client. */
  async overview(): Promise<Overview> {
    return this.request<Overview>("GET", "/api/v1/overview");
  }

  /** Ingest raw content into Brain as an immutable source. */
  async add(payload: { content: string; title?: string; kind?: string; sensitivity?: string }): Promise<Source> {
    return this.request<Source>("POST", "/api/v1/sources", {
      content: payload.content,
      title: payload.title ?? payload.content.trim().slice(0, 60),
      kind: payload.kind ?? "note",
      sensitivity: payload.sensitivity ?? "internal",
    });
  }

  /** Search canonical knowledge with optional bi-temporal time-travel filter. */
  async search(options: { query?: string; limit?: number; as_of?: string | Date; known_at?: string | Date; include_superseded?: boolean } = {}): Promise<Knowledge[]> {
    const asOfStr = options.as_of instanceof Date ? options.as_of.toISOString() : options.as_of;
    return this.request<Knowledge[]>("GET", "/api/v1/knowledge", undefined, {
      q: options.query ?? "",
      limit: options.limit ?? 20,
      as_of: asOfStr,
      known_at: options.known_at instanceof Date ? options.known_at.toISOString() : options.known_at,
      include_superseded: options.include_superseded,
    });
  }

  /** Grounded QA over canonical knowledge with citations. */
  async ask(question: string): Promise<ChatResult> {
    return this.request<ChatResult>("POST", "/api/v1/chat", { question });
  }

  /** Retrieve proposals in review inbox. */
  async proposals(status: string = "proposed"): Promise<Proposal[]> {
    return this.request<Proposal[]>("GET", "/api/v1/proposals", undefined, { status });
  }

  /** Approve a single proposal to canonical knowledge. */
  async approve(proposalId: string, options: { statement?: string; rationale?: string; supersedes_knowledge_id?: string; valid_from?: string | Date } = {}): Promise<Knowledge> {
    const vFromStr = options.valid_from instanceof Date ? options.valid_from.toISOString() : options.valid_from;
    return this.request<Knowledge>("POST", `/api/v1/proposals/${proposalId}/approve`, {
      statement: options.statement,
      rationale: options.rationale,
      supersedes_knowledge_id: options.supersedes_knowledge_id,
      valid_from: vFromStr,
    });
  }

  /** Batch approve multiple proposals in one call. */
  async batchApprove(proposalIds: string[]): Promise<BatchApprovalResult> {
    return this.request<BatchApprovalResult>("POST", "/api/v1/proposals/batch-approve", {
      proposal_ids: proposalIds,
    });
  }

  /** Reject a single proposal. */
  async reject(proposalId: string, reason: string = "Rejected by reviewer"): Promise<Proposal> {
    return this.request<Proposal>("POST", `/api/v1/proposals/${proposalId}/reject`, { reason });
  }

  /** Batch reject multiple proposals. */
  async batchReject(proposalIds: string[], reason: string = "Batch rejected"): Promise<BatchRejectResult> {
    return this.request<BatchRejectResult>("POST", "/api/v1/proposals/batch-reject", {
      proposal_ids: proposalIds,
      reason,
    });
  }

  /** Retrieve revision provenance history for a knowledge item. */
  async history(knowledgeId: string): Promise<unknown[]> {
    return this.request<unknown[]>("GET", `/api/v1/knowledge/${knowledgeId}/revisions`);
  }

  /** Preview dependencies before deleting a source. */
  async deletionPreview(sourceId: string): Promise<DeletionPreview> {
    return this.request<DeletionPreview>("GET", `/api/v1/sources/${sourceId}/deletion-preview`);
  }

  /** Execute reviewed source deletion (fails with 409 if canonical knowledge depends on it). */
  async deleteSource(sourceId: string): Promise<DeletionResult> {
    return this.request<DeletionResult>("DELETE", `/api/v1/sources/${sourceId}`);
  }

  /** List the most recently updated jobs visible in this workspace. */
  async listJobs(limit?: number): Promise<Job[]> {
    return this.request<Job[]>("GET", "/api/v1/jobs", undefined, { limit });
  }

  async timeline({ job_id, since, until, ...filters }: TimelineOptions = {}): Promise<TimelineEvent[]> {
    const path = job_id === undefined ? "/api/v1/timeline" : `/api/v1/jobs/${encodeURIComponent(job_id)}/timeline`;
    return this.request<TimelineEvent[]>("GET", path, undefined, {
      ...filters,
      since: since instanceof Date ? since.toISOString() : since,
      until: until instanceof Date ? until.toISOString() : until,
    });
  }

  /** Capture an immutable source on a job without auto-approval. */
  async captureJobSource(jobId: string, { occurred_at, ...payload }: JobSourceCapture): Promise<CapturedSource> {
    return this.request<CapturedSource>("POST", `/api/v1/jobs/${encodeURIComponent(jobId)}/sources`, {
      ...payload,
      occurred_at: occurred_at instanceof Date ? occurred_at.toISOString() : occurred_at,
    });
  }

  /** Capture a transcript on an opted-in job, with server-managed expiry. */
  async captureJobTranscript(jobId: string, { occurred_at, ...payload }: TranscriptCapture): Promise<CapturedSource> {
    return this.request<CapturedSource>("POST", `/api/v1/jobs/${encodeURIComponent(jobId)}/transcripts`, {
      ...payload,
      occurred_at: occurred_at instanceof Date ? occurred_at.toISOString() : occurred_at,
    });
  }

  /** Hide an immutable source and its timeline evidence without deleting it. */
  async redactSource(sourceId: string): Promise<void> {
    await this.request("POST", `/api/v1/sources/${encodeURIComponent(sourceId)}/redact`);
  }

  /** Create a job for cross-client handoff. */
  async createJob(payload: JobCreate): Promise<Job> {
    return this.request<Job>("POST", "/api/v1/jobs", payload);
  }

  /** Read a job, its latest checkpoint, and readable artifacts. */
  async inspectJob(jobId: string): Promise<JobDetail> {
    return this.request<JobDetail>("GET", `/api/v1/jobs/${encodeURIComponent(jobId)}`);
  }

  /** Fetch a bounded handoff brief without restating the goal. */
  async resumeJob(jobId: string, options: JobResumeOptions = {}): Promise<JobResume> {
    return this.request<JobResume>("GET", `/api/v1/jobs/${encodeURIComponent(jobId)}/resume`, undefined, {
      limit: options.limit,
      max_chars: options.max_chars,
      client: options.client,
    });
  }

  /** Save unreviewed working state; stale writes return a 409 with the current checkpoint. */
  async checkpointJob(jobId: string, payload: JobCheckpointCreate): Promise<JobDetail> {
    return this.request<JobDetail>("POST", `/api/v1/jobs/${encodeURIComponent(jobId)}/checkpoint`, payload);
  }

  /** List the built-in agents, their tool classes, and whether each is enabled. */
  async listAgentDefinitions(): Promise<AgentDefinition[]> {
    return this.request<AgentDefinition[]>("GET", "/api/v1/agents");
  }

  /** Enable, disable, or cap the sensitivity of a built-in agent (admin only). */
  async updateAgentDefinition(key: AgentKey, change: AgentDefinitionUpdate): Promise<AgentDefinition> {
    return this.request<AgentDefinition>("PATCH", `/api/v1/agents/${encodeURIComponent(key)}`, change);
  }

  /** Queue agents on a job. Repeating an idempotency key returns the same run. */
  async dispatchAgentRun(payload: AgentRunCreate): Promise<AgentRun> {
    return this.request<AgentRun>("POST", "/api/v1/agent-runs", payload);
  }

  /** List recent top-level runs with their child agent runs. */
  async listAgentRuns(options: { limit?: number; job_id?: string } = {}): Promise<AgentRun[]> {
    return this.request<AgentRun[]>("GET", "/api/v1/agent-runs", undefined, {
      limit: options.limit,
      job_id: options.job_id,
    });
  }

  /** Read a run tree: routing decision, attempts, steps, and outputs. */
  async inspectAgentRun(runId: string): Promise<AgentRun> {
    return this.request<AgentRun>("GET", `/api/v1/agent-runs/${encodeURIComponent(runId)}`);
  }

  /** Cancel a run and its unfinished child runs. */
  async cancelAgentRun(runId: string): Promise<AgentRun> {
    return this.request<AgentRun>("POST", `/api/v1/agent-runs/${encodeURIComponent(runId)}/cancel`);
  }

  /** List steps offered to outside workers or claimed by one. */
  async listAgentWork(options: { limit?: number } = {}): Promise<AgentWorkOffer[]> {
    return this.request<AgentWorkOffer[]>("GET", "/api/v1/agent-work", undefined, { limit: options.limit });
  }

  /** Take one offered step. `work` is null when nothing is on offer. */
  async claimAgentWork(payload: AgentWorkClaim): Promise<AgentWorkClaimResponse> {
    return this.request<AgentWorkClaimResponse>("POST", "/api/v1/agent-work/claim", payload);
  }

  /** Keep a claim alive. A 409 means stop: the lease moved or the run ended. */
  async heartbeatAgentWork(workId: string, payload: AgentWorkHeartbeat): Promise<AgentWorkLease> {
    return this.request<AgentWorkLease>("POST", `/api/v1/agent-work/${encodeURIComponent(workId)}/heartbeat`, payload);
  }

  /** Report a step's result. It is stored once, as an unreviewed draft. */
  async submitAgentWorkResult(workId: string, payload: AgentWorkResult): Promise<AgentWorkResultResponse> {
    return this.request<AgentWorkResultResponse>("POST", `/api/v1/agent-work/${encodeURIComponent(workId)}/result`, payload);
  }

  /** Hand a claimed step back so another worker can take it. */
  async releaseAgentWork(workId: string, payload: { lease_token: string; reason?: string }): Promise<AgentWorkResultResponse> {
    return this.request<AgentWorkResultResponse>("POST", `/api/v1/agent-work/${encodeURIComponent(workId)}/release`, payload);
  }

  /** Stage a run's verified draft as an external write. It runs only after a person approves it. */
  async stageAgentRunDelivery(runId: string, delivery: AgentRunDelivery): Promise<StagedAction> {
    return this.request<StagedAction>(
      "POST",
      `/api/v1/agent-runs/${encodeURIComponent(runId)}/deliveries`,
      delivery,
    );
  }

  async plugins(): Promise<Plugin[]> {
    return this.request<Plugin[]>("GET", "/api/v1/plugins");
  }

  async setPlugin(pluginId: string, change: { enabled?: boolean; services?: string[] }): Promise<Plugin> {
    return this.request<Plugin>("PATCH", `/api/v1/plugins/${encodeURIComponent(pluginId)}`, change);
  }

  async connections(pluginId: string): Promise<PluginConnection[]> {
    return this.request<PluginConnection[]>(
      "GET",
      `/api/v1/plugins/${encodeURIComponent(pluginId)}/connections`,
    );
  }

  async connectToken(pluginId: string, alias: string, token: string): Promise<PluginConnection> {
    return this.request<PluginConnection>(
      "POST",
      `/api/v1/plugins/${encodeURIComponent(pluginId)}/connections`,
      { alias, access_token: token },
    );
  }

  async startOAuth(pluginId: string, alias: string): Promise<{ authorize_url: string }> {
    return this.request<{ authorize_url: string }>(
      "POST",
      `/api/v1/plugins/${encodeURIComponent(pluginId)}/oauth/start`,
      { alias },
    );
  }

  async revokeConnection(pluginId: string, connectionId: string): Promise<void> {
    return this.request<void>(
      "DELETE",
      `/api/v1/plugins/${encodeURIComponent(pluginId)}/connections/${encodeURIComponent(connectionId)}`,
    );
  }

  async syncJobs(): Promise<SyncJob[]> {
    return this.request<SyncJob[]>("GET", "/api/v1/sync-jobs");
  }

  async createSyncJob(payload: {
    connection_id: string;
    service: string;
    sensitivity?: string;
    interval_minutes?: number;
  }): Promise<SyncJob> {
    return this.request<SyncJob>("POST", "/api/v1/sync-jobs", payload);
  }

  async runSyncJob(jobId: string): Promise<SyncJob> {
    return this.request<SyncJob>(
      "POST",
      `/api/v1/sync-jobs/${encodeURIComponent(jobId)}/run`,
    );
  }

  async deleteSyncJob(jobId: string): Promise<void> {
    return this.request<void>("DELETE", `/api/v1/sync-jobs/${encodeURIComponent(jobId)}`);
  }

  async startPush(jobId: string): Promise<SyncJob> {
    return this.request<SyncJob>(
      "POST",
      `/api/v1/sync-jobs/${encodeURIComponent(jobId)}/push`,
    );
  }

  async stopPush(jobId: string): Promise<void> {
    return this.request<void>(
      "DELETE",
      `/api/v1/sync-jobs/${encodeURIComponent(jobId)}/push`,
    );
  }

  async triggers(): Promise<WatchChannel[]> {
    return this.request<WatchChannel[]>("GET", "/api/v1/triggers");
  }

  async findTools(query: string = "", plugin: string = ""): Promise<ToolCatalogItem[]> {
    return this.request<ToolCatalogItem[]>("GET", "/api/v1/tools", undefined, {
      query,
      plugin,
    });
  }

  async toolSchema(name: string): Promise<ToolDetail> {
    return this.request<ToolDetail>("GET", `/api/v1/tools/${encodeURIComponent(name)}`);
  }

  async runTool(
    name: string,
    connectionId: string,
    arguments_: Record<string, unknown>,
  ): Promise<ToolRunResult | StagedAction> {
    const detail = await this.toolSchema(name);
    if (detail.risk === "read") {
      return this.request<ToolRunResult>(
        "POST",
        `/api/v1/tools/${encodeURIComponent(name)}/run`,
        { connection_id: connectionId, arguments: arguments_ },
      );
    }
    return this.request<StagedAction>("POST", "/api/v1/staged-actions", {
      tool_name: name,
      connection_id: connectionId,
      payload: arguments_,
    });
  }

  async toolCalls(limit: number = 50): Promise<ToolCall[]> {
    const rows = await this.request<ToolCall[]>("GET", "/api/v1/tool-calls");
    return rows.slice(0, Math.max(0, limit));
  }

  async stagedActions(status?: string): Promise<StagedAction[]> {
    const rows = await this.request<StagedAction[]>("GET", "/api/v1/staged-actions");
    if (status === undefined) return rows;
    return rows.filter((row) => row.status.toUpperCase() === status.toUpperCase());
  }

  async approveAction(actionId: string, payloadSha256?: string): Promise<StagedAction> {
    return this.request<StagedAction>(
      "POST",
      `/api/v1/staged-actions/${encodeURIComponent(actionId)}/approve`,
      payloadSha256 === undefined ? undefined : { payload_sha256: payloadSha256 },
    );
  }

  async rejectAction(actionId: string): Promise<StagedAction> {
    return this.request<StagedAction>(
      "POST",
      `/api/v1/staged-actions/${encodeURIComponent(actionId)}/reject`,
    );
  }

  async toolGrants(): Promise<ToolGrant[]> {
    return this.request<ToolGrant[]>("GET", "/api/v1/tool-grants");
  }

  async grantTools(
    credentialId: string,
    connectionId: string,
    toolNames: string[],
  ): Promise<ToolGrant[]> {
    return this.request<ToolGrant[]>("POST", "/api/v1/tool-grants", {
      credential_id: credentialId,
      connection_id: connectionId,
      tools: toolNames,
    });
  }

  async revokeGrant(grantId: string): Promise<void> {
    return this.request<void>("DELETE", `/api/v1/tool-grants/${encodeURIComponent(grantId)}`);
  }

  async webhooks(): Promise<WebhookTrigger[]> {
    return this.request<WebhookTrigger[]>("GET", "/api/v1/webhooks");
  }

  async createWebhook(
    name: string,
    channel: string,
    format: WebhookFormat = "brain",
  ): Promise<CreatedWebhook> {
    return this.request<CreatedWebhook>("POST", "/api/v1/webhooks", {
      name,
      channel,
      format,
    });
  }

  async deleteWebhook(webhookId: string): Promise<void> {
    return this.request<void>(
      "DELETE",
      `/api/v1/webhooks/${encodeURIComponent(webhookId)}`,
    );
  }

  async mcpServers(): Promise<McpServer[]> {
    return this.request<McpServer[]>("GET", "/api/v1/mcp-servers");
  }

  async mcpCatalog(): Promise<McpCatalog> {
    return this.request<McpCatalog>("GET", "/api/v1/mcp-catalog");
  }

  async connectMcpCatalog(
    slug: string,
    alias?: string,
  ): Promise<McpCatalogConnectResult> {
    return this.request<McpCatalogConnectResult>(
      "POST",
      `/api/v1/mcp-catalog/${encodeURIComponent(slug)}/connect`,
      alias === undefined ? {} : { alias },
    );
  }

  async pluginOAuthApp(pluginId: string): Promise<PluginOAuthApp> {
    return this.request<PluginOAuthApp>(
      "GET",
      `/api/v1/plugins/${encodeURIComponent(pluginId)}/oauth-app`,
    );
  }

  async setPluginOAuthApp(
    pluginId: string,
    clientId: string,
    clientSecret?: string,
  ): Promise<PluginOAuthApp> {
    return this.request<PluginOAuthApp>(
      "PUT",
      `/api/v1/plugins/${encodeURIComponent(pluginId)}/oauth-app`,
      {
        client_id: clientId,
        ...(clientSecret === undefined ? {} : { client_secret: clientSecret }),
      },
    );
  }

  async deletePluginOAuthApp(pluginId: string): Promise<void> {
    return this.request<void>(
      "DELETE",
      `/api/v1/plugins/${encodeURIComponent(pluginId)}/oauth-app`,
    );
  }

  async addMcpServer(
    name: string,
    slug: string,
    url: string,
    authType: McpServer["auth_type"],
  ): Promise<McpServer> {
    return this.request<McpServer>("POST", "/api/v1/mcp-servers", {
      name,
      slug,
      url,
      auth_type: authType,
    });
  }

  async refreshMcpServer(serverId: string): Promise<McpServer> {
    return this.request<McpServer>(
      "POST",
      `/api/v1/mcp-servers/${encodeURIComponent(serverId)}/refresh`,
    );
  }

  async setMcpTool(
    serverId: string,
    toolId: string,
    status?: "enabled" | "disabled",
    risk?: ToolRisk,
  ): Promise<McpServerTool> {
    const change: { status?: "enabled" | "disabled"; risk?: ToolRisk } = {};
    if (status !== undefined) change.status = status;
    if (risk !== undefined) change.risk = risk;
    return this.request<McpServerTool>(
      "PATCH",
      `/api/v1/mcp-servers/${encodeURIComponent(serverId)}/tools/${encodeURIComponent(toolId)}`,
      change,
    );
  }

  async deleteMcpServer(serverId: string): Promise<void> {
    return this.request<void>(
      "DELETE",
      `/api/v1/mcp-servers/${encodeURIComponent(serverId)}`,
    );
  }

  async enableMcpServerTools(
    serverId: string,
    scope: "read" | "all",
  ): Promise<McpServerToolsEnableResult> {
    return this.request<McpServerToolsEnableResult>(
      "POST",
      `/api/v1/mcp-servers/${encodeURIComponent(serverId)}/tools/enable`,
      { scope },
    );
  }

  async toolPolicies(): Promise<ToolPolicy[]> {
    return this.request<ToolPolicy[]>("GET", "/api/v1/tool-policies");
  }

  async createToolPolicy(payload: ToolPolicyCreate): Promise<ToolPolicy> {
    return this.request<ToolPolicy>("POST", "/api/v1/tool-policies", payload);
  }

  async deleteToolPolicy(policyId: string): Promise<void> {
    return this.request<void>(
      "DELETE",
      `/api/v1/tool-policies/${encodeURIComponent(policyId)}`,
    );
  }

  async vaultStatus(): Promise<VaultStatus> {
    return this.request<VaultStatus>("GET", "/api/v1/admin/vault/status");
  }
}
