// Vite proxies local API requests so OAuth can set the browser-binding cookie
// on a same-origin response, just as when the API serves the hosted console.
const API_URL = import.meta.env.VITE_API_URL || window.location.origin;

export function mcpServerUrl(apiBase = API_URL): string {
  return `${apiBase.replace(/\/+$/, "")}/mcp`;
}
/* The access token is deliberately NOT a build input. Vite inlines every
   `VITE_*` variable into the bundle at build time, so a `VITE_API_TOKEN` would
   hand the owner token of this Brain to anyone who opens the page and reads the
   JavaScript. The token arrives at runtime instead: pasted into the access
   screen, or exchanged from a short-lived, single-use `#claim=` fragment. A
   bare `#token=` fragment is never accepted: anyone could otherwise send a link
   that silently swaps the tab's credential for their own (login CSRF).

   Human sessions (`X-Brain-Session`) are a separate class: minted by
   `/api/v1/auth/login` after a verified identity provider assertion. A request
   may carry exactly one of the two headers. */
export const TOKEN_KEY = "brain.token";
export const SESSION_KEY = "brain.session";

/** Raised when the API refuses the token this browser is holding. */
export class Unauthorized extends Error {
  constructor(message = "That token was refused.") {
    super(message);
    this.name = "Unauthorized";
  }
}

export class Forbidden extends Error {
  constructor(message: string) {
    super(message);
    this.name = "Forbidden";
  }
}

export class Conflict extends Error {
  constructor(readonly detail: unknown) {
    super(typeof detail === "string" ? detail : "The record changed before it could be saved.");
    this.name = "Conflict";
  }
}

// Storage can be unavailable (private mode, blocked storage), in which case the
// credential still works for the life of the page but is never persisted.
let memoryToken = "";
let memorySession = "";

function storeKey(key: string, value: string): void {
  try {
    if (value) window.sessionStorage.setItem(key, value);
    else window.sessionStorage.removeItem(key);
  } catch {
    // No storage: the in-memory copy above is all we have.
  }
}

function readKey(key: string, memory: string): string {
  try {
    return window.sessionStorage.getItem(key) ?? memory;
  } catch {
    return memory;
  }
}

/** The machine token this browser is holding, if any. Never a compiled-in default. */
export function getToken(): string {
  return readKey(TOKEN_KEY, memoryToken);
}

export function getSession(): string {
  return readKey(SESSION_KEY, memorySession);
}

export function hasToken(): boolean {
  return getToken().length > 0 || getSession().length > 0;
}

export function setToken(value: string): void {
  memoryToken = value.trim();
  storeKey(TOKEN_KEY, memoryToken);
  // A request may carry exactly one credential class.
  if (memoryToken) {
    memorySession = "";
    storeKey(SESSION_KEY, "");
  }
}

export function setSession(value: string): void {
  memorySession = value.trim();
  storeKey(SESSION_KEY, memorySession);
  if (memorySession) {
    memoryToken = "";
    storeKey(TOKEN_KEY, "");
  }
}

export function clearToken(): void {
  memoryToken = "";
  memorySession = "";
  storeKey(TOKEN_KEY, "");
  storeKey(SESSION_KEY, "");
}

// Old links may still carry `#token=`. Discard it without storing it, strip it
// from the address bar so it does not linger in history, and leave whatever
// credential the tab already holds untouched; without one, show the access gate.
if (typeof window !== "undefined" && window.location.hash.startsWith("#token=")) {
  const next = hasToken() ? "" : "#/login";
  window.history.replaceState(null, "", window.location.pathname + window.location.search + next);
}

/** Which extraction engine answered, and why not a better one. */
export type Engine = {
  name: string;
  available: boolean;
  detail: string;
  container_tag: string;
  degraded: boolean;
};

export type Overview = {
  sources: number;
  proposals: number;
  canonical: number;
  pending_reviews: number;
  active_canonical: number;
  proposals_by_status: Record<"proposed" | "approved" | "rejected", number>;
  legacy_read_access_count?: number | null;
  recent_activity: Array<{ id: string; action: string; detail: string; created_at: string }>;
  engine: Engine;
};

export type Source = {
  id: string;
  title: string;
  kind: string;
  sensitivity: string;
  content: string;
  created_at: string;
  proposal_count: number;
  current_version: number;
  content_hash: string;
};

export type CaptureVia = "share" | "clipper" | "voice" | "console" | "api";
export type CapturePayload = { text: string; title?: string; url?: string; kind?: string; sensitivity?: string; via?: CaptureVia };

export type AgentNote = {
  id: string;
  author: string;
  topic: string;
  content: string;
  sensitivity: string;
  created_at: string;
  expires_at: string;
  promoted_source_id: string | null;
  promoted_at: string | null;
};
export type SourceHit = {
  source_id: string;
  source_title: string;
  source_kind: string;
  version: number;
  excerpt: string;
  speaker: string | null;
  status: "unreviewed" | "approved";
  knowledge_id: string | null;
  score: number;
};

export type Unanswered = {
  id: string;
  question: string;
  times_asked: number;
  via: string;
  near_ids: string[];
  status: "open" | "answered" | "dismissed";
  first_asked_at: string;
  last_asked_at: string;
  resolved_at: string | null;
};
export type RunBucket = "needs_me" | "in_progress" | "blocked" | "verified" | "history";
export type Assignment = { goal: string; request_id: string; due_date: string | null };
export type Run = {
  turn: {
    id: string; action: string; channel: string; status: string; reason: string;
    steps_used: number; step_budget: number; stop_reason: string; updated_at: string;
  };
  goal: string | null;
  owner: string | null;
  due_date: string | null;
  bucket: RunBucket;
};
export type RunDetail = Run & {
  turn: {
    plan: string[];
    steps: { id: string; kind: string; tool: string; summary: string; created_at: string }[];
  };
  evidence: Pick<Knowledge, "id" | "version" | "statement" | "source_excerpt"> | null;
  verified_at: string | null;
  verified_by: string | null;
};
export type OperationsData = {
  runs: Run[];
  counts: Partial<Record<RunBucket, number>>;
  worker_checked_at: string | null;
  worker_online: boolean;
  can_execute: boolean;
  can_verify: boolean;
  pending_actions: number;
};
export type JobStatus = "active" | "paused" | "completed" | "canceled";
export type JobSensitivity = "public" | "internal" | "private";
export type Job = {
  id: string; workspace_id: string; title: string; goal: string; status: JobStatus;
  sensitivity: JobSensitivity; version: number; created_by_client: string;
  created_by_actor: string; last_client: string; last_actor: string;
  created_at: string; updated_at: string;
};
export type JobCreate = Pick<Job, "title" | "goal"> & { client?: string; sensitivity?: JobSensitivity; capture_transcripts?: boolean };
export type TimelineClock = "occurred_at" | "recorded_at";
export type TimelineEventType = "job_created" | "checkpoint" | "handoff" | "source" | "transcript" | "approval" | "turn" | "tool_call";
export type TimelineEvent = {
  id: string; job_id: string | null; event_type: TimelineEventType; sensitivity: JobSensitivity;
  occurred_at: string; recorded_at: string; actor: string; client: string | null; summary: string;
  source_id: string | null; source_version_id: string | null; source_span_id: string | null;
  source_excerpt: string | null; span_start: number | null; span_end: number | null;
  knowledge_id: string | null; revision_id: string | null;
};
export type TimelineOptions = { job_id?: string; event_type?: TimelineEventType; clock?: TimelineClock; since?: string; until?: string; limit?: number };
export type JobCheckpointState = {
  next_steps: string[]; decisions: string[]; open_questions: string[]; unreviewed_drafts: string[];
  metadata: Record<string, unknown>;
};
export type JobArtifactCreate = {
  kind: string; title: string; content?: string; uri?: string | null; sensitivity?: JobSensitivity;
};
export type JobCheckpointCreate = Partial<JobCheckpointState> & {
  expected_version: number; summary: string; client?: string; status?: JobStatus; artifacts?: JobArtifactCreate[];
};
export type JobCheckpoint = JobCheckpointState & {
  id: string; job_id: string; version: number; client: string; actor: string; summary: string; created_at: string;
};
export type JobArtifact = Required<JobArtifactCreate> & {
  id: string; job_id: string; checkpoint_version: number | null; client: string; actor: string; created_at: string;
};
export type AgentKey = "researcher" | "summarizer" | "verifier";
export type AgentDefinition = {
  key: AgentKey; version: number; name: string; description: string; builtin: boolean; enabled: boolean;
  capabilities: string[]; tool_classes: string[]; forbidden_tool_classes: string[];
  max_sensitivity: JobSensitivity; step_budget: number; requires: string[]; external_allowed: boolean;
};
export type PersonaDivision = { key: string; label: string; color: string; icon: string; count: number };
export type PersonaSummary = {
  slug: string; name: string; division: string; description: string; color: string; emoji: string; vibe: string;
  tool_classes: string[];
};
export type PersonaDetail = PersonaSummary & { prompt: string; brain_guidance: string; rendered_prompt: string };
export type ExternalAgentKey = "researcher" | "summarizer";
export type AgentWork = {
  work_id: string; run_id: string; job_id: string; agent: string; question: string; state: "offered" | "claimed";
  assigned_client: string | null; worker: string | null; attempt_count: number; max_attempts: number;
  offered_at: string | null; lease_expires_at: string | null; heartbeat_at: string | null; progress: string;
};
export type AgentRunCreate = {
  external_agents?: ExternalAgentKey[]; external_client?: string; external_claim_timeout_seconds?: number; parallelism?: number;
  job_id: string; question?: string; agent?: "auto" | "pipeline" | AgentKey; client?: string; idempotency_key?: string;
  step_budget?: number; time_budget_seconds?: number; spend_budget?: number; fanout_budget?: number; max_attempts?: number;
};
export type AgentRunAttempt = {
  number: number; worker_id: string; status: string; detail: string;
  steps: { tool: string; summary: string; cost: number }[]; started_at: string; finished_at: string | null;
};
export type AgentRunClaim = { text: string; knowledge_ids: string[]; status: string };
export type AgentRunEvidence = {
  knowledge_id: string; statement: string; source_id: string; source_title: string; excerpt: string;
};
export type AgentRunOutput = {
  verdict?: string; abstained?: boolean; claims?: AgentRunClaim[]; draft?: string; verified_draft?: string;
  evidence?: AgentRunEvidence[]; open_questions?: string[];
  staged_actions?: { id: string; tool_name: string; status: string }[];
};
export type AgentRun = {
  id: string; job_id: string; parent_run_id: string | null; ordinal: number; agent_key: string; agent_version: number;
  status: string; stop_reason: string; question: string; max_sensitivity: JobSensitivity; requested_by: string; client: string;
  step_budget: number; steps_used: number; time_budget_seconds: number; spend_budget: number; spend_used: number;
  fanout_budget: number; max_attempts: number; attempt_count: number;
  created_at: string; started_at: string | null; finished_at: string | null;
  routing: {
    requested?: string; plan?: string[]; rule?: string; reason?: string; fallbacks?: string[];
    parallel?: { sub_runs: number; parallelism: number };
    external?: { agents: string[]; client: string | null; claim_timeout_seconds: number | null };
  };
  depth?: number; executor?: "builtin" | "external"; assigned_client?: string | null; leased_by?: string | null;
  heartbeat_at?: string | null; offered_at?: string | null; progress?: string; parallelism?: number;
  output: AgentRunOutput; attempts: AgentRunAttempt[]; children: AgentRun[];
};
export type JobDetail = { job: Job; latest_checkpoint: JobCheckpoint | null; artifacts: JobArtifact[] };
export type JobResumeOptions = { limit?: number; max_chars?: number; client?: string };
export type JobCanonicalKnowledge = {
  knowledge_id: string; type: string; statement: string; rationale: string; source_id: string;
  source_title: string; source_excerpt: string; revision_count: number; stale: boolean; inferred: boolean;
  valid_from: string | null; valid_to: string | null; superseded_by: string | null;
  tags: string[]; entities: string[]; as_of: string | null; due_for_review: boolean; expired: boolean;
};
export type JobResume = JobDetail & {
  canonical_knowledge: JobCanonicalKnowledge[]; owner_profile: OwnerProfile | null; unreviewed_drafts: string[]; brief: string;
};
export type ChannelPolicy = {
  channel: string;
  updated_at?: string;
  mode: "off" | "mentions" | "contextual" | "proactive";
  min_confidence: number;
  answer_threshold: number;
  allow_investigate: boolean;
  react: boolean;
};

export type TodayItem = { key: string; count: number; label: string; view: string; detail: string };
export type Today = { generated_at: string; items: TodayItem[]; top_unanswered: { id: string; question: string; times_asked: number }[] };

export type SourceVersion = {
  id: string;
  source_id: string;
  version: number;
  content_hash: string;
  content: string;
  parser_version: string;
  change_note: string;
  created_at: string;
  span_count: number;
  proposal_count: number;
};

export type Proposal = {
  id: string;
  source_id: string;
  source_title: string;
  type: string;
  statement: string;
  rationale: string;
  source_excerpt: string;
  status: string;
  critic_notes: string;
  summary?: string;
  tags?: string;
  conflict_with_id?: string | null;
  conflict_note?: string | null;
  // "update" or "contradiction" when the claim changes an approved item the
  // caller can read; approving an update revises that item instead of adding one.
  relation?: "new" | "update" | "contradiction" | "extends" | "derives";
  inferred?: boolean;
  derived_from?: string[];
  premises?: Array<{ id: string; statement: string }>;
  target_knowledge_id?: string | null;
  target_statement?: string;
  confidence?: number | null;
  // Suggested people, companies, projects and topics; confirmed at approval.
  entities?: EntityChip[];
  /** Likely to change (a price, owner, plan); approval suggests a review-by date. */
  time_sensitive?: boolean;
  suggested_expires_at?: string | null;
  expiry_phrase?: string;
  created_at: string;
};

export type DreamRun = {
  id: string;
  status: "pending" | "running" | "done" | "failed";
  requested_at: string;
  not_before: string;
  started_at: string | null;
  finished_at: string | null;
  stats: {
    duplicates_flagged?: number;
    relations_refreshed?: number;
    derived_created?: number;
    derives_skipped?: string;
  };
  error: string;
};

export type Timeframe = { as_of?: string | null; review_by?: string | null; expires_at?: string | null };
export type GardenItem = { knowledge_id: string; statement: string; detail: string; related_id?: string | null };
export type GardenSection = "due_for_review" | "expired" | "source_changed" | "conflicts" | "duplicates" | "unused";
export type CheckupProblem = "cut_off" | "formatting" | "short";
export type CheckupItem = { knowledge: Knowledge; problems: CheckupProblem[]; suggestion: string | null };
export type Checkup = { remaining: number; kept: number; retired: number; items: CheckupItem[] };
export type Gardening = Record<GardenSection, GardenItem[]> & { generated_at: string; counts: Record<GardenSection, number>; total: number };

export type EntityKind = "person" | "company" | "project" | "topic";
export type EntityChip = { id?: string | null; name: string; kind: EntityKind | string };
export type EntityRef = { name: string; kind: EntityKind };
export type Entity = { id: string; name: string; kind: EntityKind; aliases: string[]; item_count: number };
export type EntityDetail = Entity & { items: Knowledge[]; related: Entity[] };

export type OwnerProfileEntry = {
  text: string;
  knowledge_id: string;
  source_id: string;
  source_title: string;
  type: string;
  sensitivity: string;
  approved_at: string;
  expires_at?: string | null;
};

export type OwnerProfile = {
  workspace_id: string;
  owner_key: string;
  user_id?: string | null;
  static: OwnerProfileEntry[];
  dynamic: OwnerProfileEntry[];
  total_items: number;
  version: number;
  generator: string;
  built_at: string;
};

export type Knowledge = {
  id: string;
  proposal_id: string;
  source_id: string;
  source_title: string;
  type: string;
  statement: string;
  rationale: string;
  source_excerpt: string;
  status: string;
  inferred?: boolean;
  version: number;
  approved_at: string;
  valid_from?: string;
  valid_to?: string | null;
  superseded_by?: string | null;
  revision_count: number;
  stale: boolean;
  conflict_ids: string[];
  summary?: string;
  tags?: string[];
  entities?: EntityChip[];
  as_of?: string | null;
  review_by?: string | null;
  expires_at?: string | null;
  last_reviewed_at?: string | null;
  due_for_review?: boolean;
  expired?: boolean;
};

export type KnowledgeRevision = {
  id: string;
  knowledge_id: string;
  revision: number;
  statement: string;
  rationale: string;
  source_id: string;
  source_version_id: string;
  source_span_id: string | null;
  source_excerpt: string;
  change_note: string;
  approved_at: string;
};

export type KnowledgeEdge = {
  id: string;
  relation: "updates" | "extends" | "derives";
  direction: "outgoing" | "incoming";
  other_id: string;
  other_statement: string;
  other_status: string;
  proposal_id: string | null;
  created_at: string;
};

export type Integrity = {
  stale_count: number;
  conflict_count: number;
  issues: Array<{
    kind: "stale_source" | "possible_conflict";
    knowledge_id: string;
    related_id: string | null;
    detail: string;
  }>;
};

export type ChatCitation = {
  knowledge_id: string;
  source_id: string;
  source_title: string;
  excerpt: string;
  as_of?: string | null;
  due_for_review?: boolean;
  expired?: boolean;
};

export type ChatResult = {
  answer: string;
  grounded: boolean;
  citations: ChatCitation[];
  /** Approved items that share words with the question but do not answer it. */
  near_matches?: ChatCitation[];
  /** True when a model wrote the answer; each sentence names the items it relies on. */
  written?: boolean;
  sentences?: { text: string; knowledge_ids: string[] }[];
  /** Model sentences dropped because they could not be traced to their items. */
  dropped_sentences?: number;
};

export type EvalQuestion = { id: string; question: string; expected_ids: string[]; expect_abstain: boolean; note: string; created_at: string };
export type EvalSummary = {
  questions: number;
  passed: number;
  pass_rate: number | null;
  answerable: number;
  answered_correctly: number;
  mrr: number | null;
  abstain_questions: number;
  abstained_correctly: number;
  false_answers: number;
  stale_questions: number;
  write_answers?: boolean;
  [metric: string]: number | boolean | null | undefined;
};
export type EvalResult = { id: string; question: string; expect_abstain: boolean; expected_ids: string[]; passed: boolean; grounded: boolean; cited_ids: string[]; retrieved_ids: string[]; hit_rank: number | null; stale_ids: string[]; reason: string };
export type EvalRun = { id: string; label: string; summary: EvalSummary; created_at: string };
export type EvalReport = EvalRun & { results: EvalResult[] };

export type BatchReviewResult = {
  approved: string[];
  rejected: string[];
  skipped: Array<{ proposal_id: string; reason: string }>;
};

// --- Studio types ---

export type InterviewSession = {
  id: string;
  workspace_id: string;
  title: string;
  topic: string;
  person: string;
  audience: string;
  outcome: string;
  status: string;
  source_id: string | null;
  created_at: string;
  completed_at: string | null;
  question_count: number;
  response_count: number;
  extracted_count: number;
};

export type InterviewQuestion = {
  id: string;
  session_id: string;
  ordinal: number;
  question_text: string;
  response_text: string;
  extracted: boolean;
  created_at: string;
};

export type InterviewSessionDetail = InterviewSession & {
  questions: InterviewQuestion[];
};

export type Draft = {
  id: string;
  workspace_id: string;
  title: string;
  intent: string;
  audience: string;
  status: string;
  created_at: string;
  updated_at: string;
  section_count: number;
  citation_count: number;
};

export type DraftSection = {
  id: string;
  draft_id: string;
  ordinal: number;
  title: string;
  content: string;
  created_at: string;
  citations: Array<{ id: string; section_id: string; knowledge_id: string; created_at: string }>;
  knowledge_items: Array<{ id: string; statement: string; type: string; source_excerpt?: string }>;
};

export type DraftDetail = Draft & {
  sections: DraftSection[];
};

/** The server's own wording for a refusal, when it sent one. */
async function refusedDetail(response: Response): Promise<string | undefined> {
  const payload = await response.json().catch(() => null);
  return typeof payload?.detail === "string" ? payload.detail : undefined;
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const session = getSession();
  const token = getToken();
  const authHeaders: Record<string, string> = {};
  const isFormData =
    typeof FormData !== "undefined" && options.body instanceof FormData;
  // Exactly one credential class per request — matches the API invariant.
  if (session) authHeaders["X-Brain-Session"] = session;
  else if (token) authHeaders["X-Brain-Token"] = token;
  const headers: Record<string, string> = {};
  if (!isFormData) headers["Content-Type"] = "application/json";
  const response = await fetch(`${API_URL}${path}`, {
    ...options,
    headers: {
      ...headers,
      ...authHeaders,
      ...options.headers,
    },
  });
  // A refused credential is a different thing from a failed request: it means
  // the page should go back to asking for one instead of reporting a broken Brain.
  if (response.status === 401) {
    throw new Unauthorized(await refusedDetail(response));
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => ({ detail: response.statusText }));
    const message = payload.detail ?? "The Brain could not complete that request.";
    if (response.status === 403) throw new Forbidden(message);
    if (response.status === 409) throw new Conflict(message);
    throw new Error(message);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return response.json() as Promise<T>;
}

export type AuthStatus = {
  sign_in_available: boolean;
  provider: string | null;
};

export type AuthUser = {
  id: string;
  provider: string;
  email: string;
  display_name: string;
  picture_url?: string;
};

export type WorkspaceMembership = {
  workspace_id: string;
  workspace_slug: string;
  workspace_name: string;
  role: string;
};
export type Membership = WorkspaceMembership;

export const KNOWN_SCOPES = [
  "brain:read",
  "brain:ask",
  "sources:read",
  "sources:write",
  "reviews:read",
  "reviews:write",
  "memory:read",
  "memory:write",
  "imports:create",
  "graph:read",
  "skills:read",
  "skills:execute",
  "connectors:read",
  "connectors:manage",
  "tools:run",
  "turns:read",
  "turns:execute",
  "admin",
] as const;

export type AgentToken = {
  id: string;
  workspace_id: string;
  principal_preview: string;
  role: string;
  name: string;
  max_sensitivity: "public" | "internal" | "private" | null;
  scope: string | null;
  scopes: string[];
  expires_at: string | null;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  legacy_read_access: boolean;
  kind: "api_key" | "legacy_grant";
  trusted: boolean;
};

export type Workspace = {
  id: string;
  slug: string;
  name: string;
  created_at: string;
};

export type AgentActivity = {
  actor: string | null;
  context: string;
  query: string | null;
  knowledge_id: string;
  statement: string;
  created_at: string;
};

export type ConnectedAccount = {
  connected_account_id: string;
  toolkit_slug: string;
  alias: string;
  provider_account_id: string;
  display_name: string;
  status: string;
  expires_at: string | null;
  credential_state: string;
};

export type LinkStart = { authorization_url: string; session_uri: string };

export type AppCredentialsResult = {
  toolkit_slug: string;
  client_id: string;
  environment: string;
  scopes: string | null;
  saved: boolean;
};

export type AppConfig = { redirect_uri: string };

export type ToolRisk = "read" | "write" | "destructive" | "external-send";

export type PluginTool = {
  name: string;
  description: string;
  risk: ToolRisk;
  service: string;
  handler: string;
  input_schema: Record<string, unknown>;
  runnable: boolean;
};

export type PluginService = { id: string; name: string; scopes: string[]; enabled: boolean };

export type Plugin = {
  id: string;
  name: string;
  version: string;
  description: string;
  auth_type: "none" | "token" | "oauth2" | "oauth" | "bridge";
  enabled: boolean;
  can_ingest: boolean;
  // Syncs on a schedule through a saved connection.
  can_sync?: boolean;
  // An OAuth plugin whose client is configured on the server.
  oauth_ready?: boolean;
  // Gmail push needs server-side Pub/Sub topic and subscription settings.
  gmail_push_ready?: boolean;
  services: PluginService[];
  tools: PluginTool[];
};

export type McpToolStatus = "pending_review" | "enabled" | "disabled" | "changed";
export type McpServerTool = {
  id: string;
  remote_name: string;
  name: string;
  description: string;
  screening_flags?: string[];
  risk: ToolRisk;
  risk_source: "annotation" | "default" | "admin";
  status: McpToolStatus;
  definition_sha256: string;
};
export type McpServer = {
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
};

export type McpCatalogEntry = {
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
};
export type McpCatalog = { entries: McpCatalogEntry[] };
export type PluginOAuthAppSetup = {
  console_url: string;
  steps: string[];
  links: { label: string; url: string }[];
  apis: string[];
};
export type PluginOAuthApp = {
  source: "console" | "server" | "none";
  client_id: string | null;
  has_secret: boolean;
  redirect_uri: string;
  scopes: string[];
  setup: PluginOAuthAppSetup | null;
};
export type VaultStatus = {
  active_kid: string | null;
  keys: string[];
  entries_by_kid: Record<string, number>;
  legacy_entries: number;
  key_source: "env" | "file" | "oci" | "none";
  key_file_path?: string;
};

// A saved provider account. The token stays in the server's vault; only its state is visible.
export type PluginConnection = {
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
};

// A recurring pull of one service through one connection. The cursor stays on the server.
export type SyncJob = {
  id: string;
  plugin_id: string;
  service: string;
  connection_id: string;
  status: "idle" | "running" | "paused" | "error" | string;
  sensitivity: string;
  interval_minutes: number;
  items_synced: number;
  last_run_at: string | null;
  next_run_at: string | null;
  last_error: string;
  created_at: string;
  push?: { status: string; expires_at: string } | null;
};

export type WebhookFormat = "brain" | "github";
export type WebhookTrigger = {
  id: string;
  name: string;
  channel: string;
  format: WebhookFormat;
  status: string;
  last_event_at: string | null;
  created_at: string;
};
export type CreatedWebhook = WebhookTrigger & { url: string; secret: string };

export type StagedAction = {
  id: string;
  created_by_kind?: string;
  tool_name: string;
  plugin_id?: string;
  risk?: ToolRisk | "";
  payload_sha256?: string;
  connection_id?: string;
  account_alias: string;
  payload: Record<string, unknown>;
  status: string;
  result_urn: string;
  error: string;
  created_at: string;
  decided_at: string | null;
};

export type ToolRunResult = {
  tool: string;
  untrusted: boolean;
  data: Record<string, unknown>;
  truncated: boolean;
  screening?: { flags: string[] };
  source_id?: string | null;
};

export type ToolCall = {
  id: string;
  plugin_id: string;
  tool_name: string;
  risk: ToolRisk;
  connection_id: string;
  staged_action_id: string;
  status: "ok" | "error" | "unknown" | "provider_error" | "blocked" | "staged";
  http_status: number | null;
  error: string;
  duration_ms: number;
  created_at: string;
};

export type ToolGrant = {
  id: string;
  credential_id: string;
  credential_name: string;
  connection_id: string;
  connection_alias: string;
  tool_name: string;
  created_at: string;
  revoked_at: string | null;
};

export type ToolPolicy = {
  id: string;
  name: string;
  tool_pattern: string;
  effect: "deny" | "owner_admin_approval";
  recipient_domains: string[] | null;
  applies_to: "all" | "agent_keys";
  enabled: boolean;
  created_by: string;
  created_at: string;
};

export type ToolPolicyChange = {
  name?: string;
  tool_pattern?: string;
  effect?: ToolPolicy["effect"];
  recipient_domains?: string[] | null;
  applies_to?: ToolPolicy["applies_to"];
  enabled?: boolean;
};

export type ToolPolicyCreate = Pick<
  ToolPolicy,
  "name" | "tool_pattern" | "effect" | "recipient_domains" | "applies_to" | "enabled"
>;

export type McpConnection = {
  id: string;
  client_id: string;
  client_name: string;
  source_kind: string;
  principal_preview: string;
  role: string;
  user_agent: string;
  access_count: number;
  first_seen: string;
  last_seen: string;
  status: string;
};

export type GraphMemory = {
  id: string;
  memory: string;
  content: string | null;
  version: number;
  memoryRelations: Record<string, string>;
  isInferred?: boolean;
  validTo?: string | null;
  supersededBy?: string | null;
  valid_from?: string | null;
  valid_to?: string | null;
  superseded_by?: string | null;
};
export type GraphDocument = { id: string; title: string; summary: string; documentType: string; createdAt: string; updatedAt: string; memories: GraphMemory[] };
export type GraphEdge = { source: string; target: string; edgeType: string; edgeId?: string; createdAt?: string };
export type GraphEntity = { id: string; name: string; kind: string; memoryCount: number };
export type Graph = { documents: GraphDocument[]; edges: GraphEdge[]; entities?: GraphEntity[] };

export type WorkspacePolicy = {
  workspace_id?: string;
  capture_approval_mode: "always_review" | "by_sensitivity" | "trusted_keys" | "auto_approve_all";
  auto_approve_enabled: boolean;
  auto_approve_types: string;
  auto_approve_max_sensitivity: string;
  require_clean_critic: boolean;
  require_zero_conflicts: boolean;
};

export type RestorePreview = {
  schema_version: number;
  valid: boolean;
  empty_workspace: boolean;
  counts: Record<string, number>;
  blockers?: string[];
  source_id?: string;
  blocked?: boolean;
  reason?: string;
};

export type TransferPreview = RestorePreview & {
  source_workspace_id: string | null;
  dropped: string[];
  remapped_ids: number;
};

export type ChatImportPreview = {
  provider: string;
  conversations: Array<{
    external_id: string;
    title: string;
    created_at: string | null;
    user_turns: number;
    assistant_turns: number;
    chars: number;
  }>;
  unreadable: Array<{
    external_id: string | null;
    title: string;
    reason: string;
  }>;
  total: number;
};

export type ChatImportResult = {
  provider: string;
  created: Array<{ source_id: string; title: string; proposals: number }>;
  skipped: Array<{ external_id: string | null; title: string; reason: string }>;
};

export type DeletionResult = {
  source_id: string;
  deleted: boolean;
  versions_deleted: number;
  spans_deleted: number;
  proposals_deleted: number;
  detail: string;
};

export type LoginResult = {
  session_token: string;
  expires_at: string;
  user: AuthUser;
};

export const api = {
  claimLocalToken: async (code: string): Promise<string> => {
    const response = await fetch(`${API_URL}/api/v1/local/claim`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    });
    const body = await response.json();
    if (!response.ok) {
      throw new Error(body.detail ?? "The local access link could not be claimed.");
    }
    return body.token;
  },
  authStatus: () =>
    fetch(`${API_URL}/api/v1/auth/status`).then(async (response) => {
      if (!response.ok) return { sign_in_available: false, provider: null } as AuthStatus;
      return response.json() as Promise<AuthStatus>;
    }),
  /** A single-use nonce for a provider redirect; `login` must send it back. */
  authNonce: async () => {
    const result = await fetch(`${API_URL}/api/v1/auth/nonce`, { method: "POST" });
    if (!result.ok) throw new Error("Sign-in is not available right now. Try again.");
    return (await result.json()) as { nonce: string; expires_at: string };
  },
  login: async (credential: string, nonce?: string) => {
    const result = await fetch(`${API_URL}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(nonce ? { credential, nonce } : { credential }),
    });
    if (result.status === 401) {
      throw new Unauthorized(await refusedDetail(result));
    }
    if (!result.ok) {
      const payload = await result.json().catch(() => ({ detail: result.statusText }));
      throw new Error(payload.detail ?? "Sign-in failed.");
    }
    const body = (await result.json()) as LoginResult;
    setSession(body.session_token);
    return body;
  },
  logout: async () => {
    const session = getSession();
    if (!session) {
      clearToken();
      return;
    }
    let response: Response;
    try {
      response = await fetch(`${API_URL}/api/v1/auth/logout`, {
        method: "POST",
        headers: { "X-Brain-Session": session },
      });
    } catch {
      throw new Error("Sign-out didn't finish. Try again in a minute.");
    }
    if (!response.ok && response.status !== 401) {
      throw new Error("Sign-out didn't finish. Try again in a minute.");
    }
    clearToken();
  },
  me: () => request<{ user: AuthUser; memberships: Membership[] }>("/api/v1/auth/me"),
  bootstrap: () =>
    request<{ user: AuthUser; memberships: Membership[] }>("/api/v1/auth/bootstrap", { method: "POST" }),
  workspaces: () => request<Workspace[]>("/api/v1/workspaces"),
  mcpConnections: () => request<McpConnection[]>("/api/v1/mcp/connections"),
  agentTokens: (workspaceSlug: string) =>
    request<AgentToken[]>(`/api/v1/workspaces/${encodeURIComponent(workspaceSlug)}/tokens`),
  setAgentTrusted: (credentialId: string, trusted: boolean, workspaceSlug: string) =>
    request<AgentToken>(
      `/api/v1/workspaces/${encodeURIComponent(workspaceSlug)}/tokens/${encodeURIComponent(credentialId)}/trust`,
      { method: "PATCH", body: JSON.stringify({ trusted }) },
    ),
  createAgentToken: (
    payload: {
      name: string;
      role: string;
      scopes: string[];
      max_sensitivity: AgentToken["max_sensitivity"];
      expires_in_hours?: number;
    },
    workspaceSlug: string,
  ) =>
    request<{
      id: string;
      workspace_id: string;
      principal: string;
      role: string;
      name: string;
      max_sensitivity: AgentToken["max_sensitivity"];
      scopes: string[];
      expires_at: string | null;
      created_at: string;
    }>(`/api/v1/workspaces/${encodeURIComponent(workspaceSlug)}/tokens`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  revokeAgentToken: (credentialId: string, workspaceSlug: string) =>
    request<void>(
      `/api/v1/workspaces/${encodeURIComponent(workspaceSlug)}/tokens/${encodeURIComponent(credentialId)}`,
      { method: "DELETE" },
    ),
  restrictAgentTokenReadAccess: (credentialId: string, workspaceSlug: string) =>
    request<void>(
      `/api/v1/workspaces/${encodeURIComponent(workspaceSlug)}/tokens/${encodeURIComponent(credentialId)}/read-access`,
      {
        method: "PATCH",
        body: JSON.stringify({ legacy_read_access: false }),
      },
    ),
  agentActivity: (actor?: string, limit = 100) =>
    request<AgentActivity[]>(
      `/api/v1/agents/activity?${new URLSearchParams({
        ...(actor ? { actor } : {}),
        limit: String(limit),
      })}`,
    ),
  connectedAccounts: () => request<ConnectedAccount[]>("/api/v1/connections"),
  startConnectionLink: (toolkitSlug: string, alias: string) =>
    request<LinkStart>("/api/v1/connections/link", {
      method: "POST",
      body: JSON.stringify({ toolkit_slug: toolkitSlug, alias }),
    }),
  renameConnection: (accountId: string, alias: string) =>
    request<{ connected_account_id: string; alias: string }>(`/api/v1/connections/${accountId}`, {
      method: "PATCH",
      body: JSON.stringify({ alias }),
    }),
  appConfig: () => request<AppConfig>("/api/v1/connections/app-config"),
  setAppCredentials: (toolkitSlug: string, clientId: string, clientSecret: string | null, environment: string, scopes: string | null) =>
    request<AppCredentialsResult>("/api/v1/connections/app-credentials", {
      method: "PUT",
      body: JSON.stringify({ toolkit_slug: toolkitSlug, client_id: clientId, client_secret: clientSecret, environment, scopes }),
    }),
  verifyOAuthSession: (sessionUri: string) =>
    request<{ connected_account_id: string; status: string }>("/api/v1/oauth/verify", {
      method: "POST",
      body: JSON.stringify({ session_uri: sessionUri }),
    }),
  stagedActions: () => request<StagedAction[]>("/api/v1/staged-actions"),
  stageAction: (toolName: string, accountAlias: string, payload: Record<string, unknown>, connectionId?: string) =>
    request<StagedAction>("/api/v1/staged-actions", {
      method: "POST",
      body: JSON.stringify({ tool_name: toolName, account_alias: accountAlias, connection_id: connectionId, payload }),
    }),
  approveStagedAction: (id: string, payloadSha256?: string) =>
    request<StagedAction>(`/api/v1/staged-actions/${id}/approve`, {
      method: "POST",
      ...(payloadSha256 ? { body: JSON.stringify({ payload_sha256: payloadSha256 }) } : {}),
  }),
  plugins: () => request<Plugin[]>("/api/v1/plugins"),
  mcpCatalog: () => request<McpCatalog>("/api/v1/mcp-catalog"),
  connectMcpCatalog: (slug: string, alias = "default") =>
    request<{ authorization_url: string; server_id: string }>(`/api/v1/mcp-catalog/${encodeURIComponent(slug)}/connect`, {
      method: "POST",
      body: JSON.stringify({ alias }),
    }),
  pluginOAuthApp: (pluginId: string) =>
    request<PluginOAuthApp>(`/api/v1/plugins/${encodeURIComponent(pluginId)}/oauth-app`),
  savePluginOAuthApp: (pluginId: string, payload: { client_id: string; client_secret?: string }) =>
    request<PluginOAuthApp>(`/api/v1/plugins/${encodeURIComponent(pluginId)}/oauth-app`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deletePluginOAuthApp: (pluginId: string) =>
    request<void>(`/api/v1/plugins/${encodeURIComponent(pluginId)}/oauth-app`, { method: "DELETE" }),
  vaultStatus: () => request<VaultStatus>("/api/v1/admin/vault/status"),
  mcpServers: () => request<McpServer[]>("/api/v1/mcp-servers"),
  createMcpServer: (payload: { name: string; slug: string; url: string; auth_type: McpServer["auth_type"] }) =>
    request<McpServer>("/api/v1/mcp-servers", { method: "POST", body: JSON.stringify(payload) }),
  updateMcpServer: (id: string, status: McpServer["status"]) =>
    request<McpServer>(`/api/v1/mcp-servers/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  deleteMcpServer: (id: string) =>
    request<void>(`/api/v1/mcp-servers/${encodeURIComponent(id)}`, { method: "DELETE" }),
  refreshMcpServer: (id: string) =>
    request<McpServer>(`/api/v1/mcp-servers/${encodeURIComponent(id)}/refresh`, { method: "POST" }),
  updateMcpServerTool: (serverId: string, toolId: string, change: { status?: "enabled" | "disabled"; risk?: ToolRisk }) =>
    request<McpServerTool>(
      `/api/v1/mcp-servers/${encodeURIComponent(serverId)}/tools/${encodeURIComponent(toolId)}`,
      { method: "PATCH", body: JSON.stringify(change) },
    ),
  enableMcpServerTools: (serverId: string, scope: "read" | "all") =>
    request<{
      scope: "read" | "all";
      enabled: number;
      skipped_screened: number;
      skipped_out_of_scope: number;
      skipped_changed: number;
    }>(
      `/api/v1/mcp-servers/${encodeURIComponent(serverId)}/tools/enable`,
      { method: "POST", body: JSON.stringify({ scope }) },
    ),
  updatePlugin: (pluginId: string, change: { enabled?: boolean; services?: string[] }) =>
    request<Plugin>(`/api/v1/plugins/${pluginId}`, { method: "PATCH", body: JSON.stringify(change) }),
  pluginConnections: (pluginId: string) => request<PluginConnection[]>(`/api/v1/plugins/${pluginId}/connections`),
  runTool: (name: string, body: { connection_id: string; arguments: Record<string, unknown>; capture?: boolean }) =>
    request<ToolRunResult>(`/api/v1/tools/${encodeURIComponent(name)}/run`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  toolCalls: () => request<ToolCall[]>("/api/v1/tool-calls"),
  toolGrants: () => request<ToolGrant[]>("/api/v1/tool-grants"),
  toolPolicies: () => request<ToolPolicy[]>("/api/v1/tool-policies"),
  createToolPolicy: (payload: ToolPolicyCreate) =>
    request<ToolPolicy>("/api/v1/tool-policies", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateToolPolicy: (id: string, payload: ToolPolicyChange) =>
    request<ToolPolicy>(`/api/v1/tool-policies/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteToolPolicy: (id: string) =>
    request<void>(`/api/v1/tool-policies/${encodeURIComponent(id)}`, { method: "DELETE" }),
  createToolGrant: (credentialId: string, connectionId: string, tools: string[]) =>
    request<ToolGrant[]>("/api/v1/tool-grants", {
      method: "POST",
      body: JSON.stringify({ credential_id: credentialId, connection_id: connectionId, tools }),
    }),
  revokeToolGrant: (grantId: string) =>
    request<void>(`/api/v1/tool-grants/${encodeURIComponent(grantId)}`, { method: "DELETE" }),
  savePluginConnection: (pluginId: string, payload: { alias: string; access_token?: string; account_label?: string }) =>
    request<PluginConnection>(`/api/v1/plugins/${pluginId}/connections`, { method: "POST", body: JSON.stringify(payload) }),
  revokePluginConnection: (pluginId: string, connectionId: string) =>
    request<void>(`/api/v1/plugins/${pluginId}/connections/${connectionId}`, { method: "DELETE" }),
  startPluginOAuth: (pluginId: string, alias: string) =>
    request<{ authorize_url: string }>(`/api/v1/plugins/${pluginId}/oauth/start`, { method: "POST", body: JSON.stringify({ alias }) }),
  syncJobs: () => request<SyncJob[]>("/api/v1/sync-jobs"),
  createSyncJob: (payload: { connection_id: string; service: string }) =>
    request<SyncJob>("/api/v1/sync-jobs", { method: "POST", body: JSON.stringify(payload) }),
  runSyncJob: (id: string) => request<SyncJob>(`/api/v1/sync-jobs/${id}/run`, { method: "POST" }),
  startSyncJobPush: (id: string) =>
    request<SyncJob>(`/api/v1/sync-jobs/${id}/push`, { method: "POST" }),
  stopSyncJobPush: (id: string) =>
    request<void>(`/api/v1/sync-jobs/${id}/push`, { method: "DELETE" }),
  deleteSyncJob: (id: string) => request<void>(`/api/v1/sync-jobs/${id}`, { method: "DELETE" }),
  webhooks: () => request<WebhookTrigger[]>("/api/v1/webhooks"),
  createWebhook: (payload: { name: string; channel: string; format: WebhookFormat }) =>
    request<CreatedWebhook>("/api/v1/webhooks", { method: "POST", body: JSON.stringify(payload) }),
  deleteWebhook: (id: string) =>
    request<void>(`/api/v1/webhooks/${encodeURIComponent(id)}`, { method: "DELETE" }),
  rejectStagedAction: (id: string) =>
    request<StagedAction>(`/api/v1/staged-actions/${id}/reject`, { method: "POST" }),
  graph: (includeSuperseded: boolean = false) =>
    request<Graph>(includeSuperseded ? "/api/v1/graph?include_superseded=true" : "/api/v1/graph"),
  overview: () => request<Overview>("/api/v1/overview"),
  sources: () => request<Source[]>("/api/v1/sources"),
  sourceVersions: (id: string) => request<SourceVersion[]>(`/api/v1/sources/${id}/versions`),
  addSourceVersion: (id: string, content: string, changeNote: string) =>
    request<SourceVersion>(`/api/v1/sources/${id}/versions`, {
      method: "POST",
      body: JSON.stringify({ content, change_note: changeNote }),
    }),
  deletionPreview: (id: string) =>
    request<{ source_id: string; source_title: string; canonical_items: number; knowledge_revisions: number; proposals: number; source_versions: number; blocked: boolean; reason: string }>(`/api/v1/sources/${id}/deletion-preview`),
  deleteSource: (id: string) =>
    request<DeletionResult>(`/api/v1/sources/${id}`, { method: "DELETE" }),
  proposals: () => request<Proposal[]>("/api/v1/proposals?status=proposed"),
  dreaming: () => request<DreamRun[]>("/api/v1/dreaming"),
  runDreaming: () => request<DreamRun>("/api/v1/dreaming/run", { method: "POST" }),
  knowledge: (
    query = "",
    options?: { as_of?: string; include_superseded?: boolean; limit?: number }
  ) => {
    const params = new URLSearchParams();
    if (query) params.set("q", query);
    if (options?.as_of) params.set("as_of", options.as_of);
    if (options?.include_superseded) params.set("include_superseded", "true");
    if (options?.limit !== undefined) params.set("limit", String(options.limit));
    const qs = params.toString();
    return request<Knowledge[]>(`/api/v1/knowledge${qs ? `?${qs}` : ""}`);
  },
  knowledgeRecord: (id: string) => request<Knowledge>(`/api/v1/knowledge/${id}`),
  knowledgeRevisions: (id: string) =>
    request<KnowledgeRevision[]>(`/api/v1/knowledge/${id}/revisions`),
  knowledgeEdges: (id: string) =>
    request<KnowledgeEdge[]>(`/api/v1/knowledge/${id}/edges`),
  supersedeKnowledge: (
    id: string,
    statement: string,
    rationale: string,
    changeNote: string,
  ) =>
    request<Knowledge>(`/api/v1/knowledge/${id}/supersede`, {
      method: "POST",
      body: JSON.stringify({ statement, rationale, change_note: changeNote }),
    }),
  integrity: () => request<Integrity>("/api/v1/integrity"),
  createSource: (payload: Pick<Source, "title" | "kind" | "sensitivity" | "content">) =>
    request<Source>("/api/v1/sources", { method: "POST", body: JSON.stringify(payload) }),
  capture: (payload: CapturePayload) =>
    request<Source>("/api/v1/capture", { method: "POST", body: JSON.stringify(payload) }),
  today: () => request<Today>("/api/v1/today"),
  operations: (bucket?: RunBucket, offset = 0, limit = 30) => {
    const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
    if (bucket) params.set("bucket", bucket);
    return request<OperationsData>(`/api/v1/operations?${params}`);
  },
  listJobs: (limit = 30) => request<Job[]>(`/api/v1/jobs?${new URLSearchParams({ limit: String(limit) })}`),
  timeline: ({ job_id, ...options }: TimelineOptions = {}) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(options)) if (value !== undefined) params.set(key, String(value));
    const path = job_id === undefined ? "/api/v1/timeline" : `/api/v1/jobs/${encodeURIComponent(job_id)}/timeline`;
    return request<TimelineEvent[]>(`${path}${params.size ? `?${params}` : ""}`);
  },
  createJob: (payload: JobCreate) => request<Job>("/api/v1/jobs", { method: "POST", body: JSON.stringify(payload) }),
  inspectJob: (id: string) => request<JobDetail>(`/api/v1/jobs/${encodeURIComponent(id)}`),
  resumeJob: (id: string, options: JobResumeOptions = {}) => {
    const params = new URLSearchParams();
    if (options.limit !== undefined) params.set("limit", String(options.limit));
    if (options.max_chars !== undefined) params.set("max_chars", String(options.max_chars));
    if (options.client !== undefined) params.set("client", options.client);
    return request<JobResume>(`/api/v1/jobs/${encodeURIComponent(id)}/resume${params.size ? `?${params}` : ""}`);
  },
  checkpointJob: (id: string, payload: JobCheckpointCreate) => request<JobDetail>(
    `/api/v1/jobs/${encodeURIComponent(id)}/checkpoint`, { method: "POST", body: JSON.stringify(payload) },
  ),
  listAgentDefinitions: () => request<AgentDefinition[]>("/api/v1/agents"),
  listPersonaDivisions: () => request<PersonaDivision[]>("/api/v1/personas/divisions"),
  listPersonas: ({ q, division, limit, offset }: { q?: string; division?: string; limit?: number; offset?: number } = {}) => {
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (division) params.set("division", division);
    if (limit !== undefined) params.set("limit", String(limit));
    if (offset !== undefined) params.set("offset", String(offset));
    return request<PersonaSummary[]>(`/api/v1/personas${params.size ? `?${params}` : ""}`);
  },
  getPersona: (slug: string, { task, job_id }: { task?: string; job_id?: string } = {}) => {
    const params = new URLSearchParams();
    if (task) params.set("task", task);
    if (job_id) params.set("job_id", job_id);
    return request<PersonaDetail>(`/api/v1/personas/${encodeURIComponent(slug)}${params.size ? `?${params}` : ""}`);
  },
  listAgentWork: (limit = 30) => request<AgentWork[]>(`/api/v1/agent-work?${new URLSearchParams({ limit: String(limit) })}`),
  updateAgentDefinition: (key: string, change: { enabled?: boolean; max_sensitivity?: JobSensitivity; external_allowed?: boolean }) =>
    request<AgentDefinition>(`/api/v1/agents/${encodeURIComponent(key)}`, { method: "PATCH", body: JSON.stringify(change) }),
  dispatchAgentRun: (payload: AgentRunCreate) =>
    request<AgentRun>("/api/v1/agent-runs", { method: "POST", body: JSON.stringify(payload) }),
  listAgentRuns: (limit = 30) => request<AgentRun[]>(`/api/v1/agent-runs?${new URLSearchParams({ limit: String(limit) })}`),
  inspectAgentRun: (id: string) => request<AgentRun>(`/api/v1/agent-runs/${encodeURIComponent(id)}`),
  cancelAgentRun: (id: string) => request<AgentRun>(`/api/v1/agent-runs/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  runDetail: (id: string) => request<RunDetail>(`/api/v1/operations/${encodeURIComponent(id)}`),
  assignGoal: (assignment: Assignment) => request<{ turn_id: string }>("/api/v1/work-items", {
    method: "POST", body: JSON.stringify(assignment),
  }),
  verifyGoal: (id: string) => request<void>(`/api/v1/work-items/${encodeURIComponent(id)}/verify`, { method: "POST" }),
  stopTurn: async (id: string) => {
    await request(`/api/v1/turns/${encodeURIComponent(id)}/stop`, { method: "POST" });
  },
  channelPolicies: () => request<ChannelPolicy[]>("/api/v1/proactivity"),
  setChannelPolicy: ({ updated_at, ...policy }: ChannelPolicy) => request<ChannelPolicy>("/api/v1/proactivity", {
    method: "PUT", body: JSON.stringify({ ...policy, expected_updated_at: updated_at ?? "new" }),
  }),
  unanswered: (status: "open" | "answered" | "dismissed" | "all" = "open") =>
    request<Unanswered[]>(`/api/v1/unanswered?${new URLSearchParams({ status })}`),
  dismissUnanswered: (id: string) =>
    request<Unanswered>(`/api/v1/unanswered/${id}/dismiss`, { method: "POST" }),
  scratchpad: (topic = "") => request<AgentNote[]>(`/api/v1/scratchpad${topic ? `?${new URLSearchParams({ topic })}` : ""}`),
  deleteNote: (id: string) => request<void>(`/api/v1/scratchpad/${id}`, { method: "DELETE" }),
  promoteNote: (id: string, title = "") =>
    request<Source>(`/api/v1/scratchpad/${id}/promote`, { method: "POST", body: JSON.stringify({ title }) }),
  searchSources: (query: string, limit = 10) =>
    request<SourceHit[]>(`/api/v1/search/sources?${new URLSearchParams({ q: query, limit: String(limit) })}`),

  connectorIngest: (provider: string, payload: { document_id: string; connection_id?: string; access_token?: string; sensitivity?: string; kind?: string }) =>
    request<Source>(`/api/v1/connectors/${provider}/ingest`, { method: "POST", body: JSON.stringify(payload) }),
  approveProposal: (
    id: string,
    statement: string,
    rationale: string,
    optionsOrTags?: string[] | { valid_from?: string; supersedes_knowledge_id?: string; tags?: string[]; as_new?: boolean; entities?: EntityRef[]; as_of?: string | null; review_by?: string | null; expires_at?: string | null },
    asNew?: boolean,
    entities?: EntityRef[],
    dates?: Timeframe
  ) => {
    let payload: Record<string, unknown> = { statement, rationale };
    if (Array.isArray(optionsOrTags)) {
      payload.tags = optionsOrTags;
      if (asNew) payload.as_new = true;
      if (entities) payload.entities = entities;
      if (dates) Object.assign(payload, dates);
    } else if (optionsOrTags) {
      payload = { ...payload, ...optionsOrTags };
      if (asNew) payload.as_new = true;
      if (entities) payload.entities = entities;
      if (dates) Object.assign(payload, dates);
    } else {
      if (asNew) payload.as_new = true;
      if (entities) payload.entities = entities;
      if (dates) Object.assign(payload, dates);
    }
    return request<Knowledge>(`/api/v1/proposals/${id}/approve`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  batchApproveProposals: (proposal_ids: string[]) =>
    request<{ approved: number; failed: number; knowledge_ids: string[]; errors: { proposal_id: string; error: string }[] }>("/api/v1/proposals/batch-approve", {
      method: "POST",
      body: JSON.stringify({ proposal_ids }),
    }),
  setTimeframe: (id: string, changes: Timeframe) =>
    request<Knowledge>(`/api/v1/knowledge/${id}/timeframe`, { method: "PATCH", body: JSON.stringify(changes) }),
  markReviewed: (id: string, nextReviewDays: number | null = 90) =>
    request<Knowledge>(`/api/v1/knowledge/${id}/reviewed`, { method: "POST", body: JSON.stringify({ next_review_days: nextReviewDays }) }),
  checkup: (limit = 300) => request<Checkup>(`/api/v1/knowledge/checkup?limit=${limit}`),
  retiredKnowledge: () => request<Knowledge[]>("/api/v1/knowledge/retired"),
  retireKnowledge: (id: string, reason: string) =>
    request<Knowledge>(`/api/v1/knowledge/${id}/retire`, { method: "POST", body: JSON.stringify({ reason }) }),
  restoreKnowledge: (id: string) => request<Knowledge>(`/api/v1/knowledge/${id}/restore`, { method: "POST" }),
  gardening: () => request<Gardening>("/api/v1/gardening"),
  sendGardening: (force = false) =>
    request<{ sent: boolean; reason: string; text: string }>(`/api/v1/routines/gardening/send${force ? "?force=true" : ""}`, { method: "POST" }),
  entities: (kind?: EntityKind, query = "") =>
    request<Entity[]>(`/api/v1/entities?${new URLSearchParams({ ...(kind ? { kind } : {}), ...(query ? { q: query } : {}) })}`),
  profile: (limit = 25) =>
    request<OwnerProfile>(`/api/v1/profile?${new URLSearchParams({ limit: String(limit) })}`),
  rebuildProfile: (limit = 25) =>
    request<OwnerProfile>(`/api/v1/profile/rebuild?${new URLSearchParams({ limit: String(limit) })}`, { method: "POST" }),
  entity: (id: string) => request<EntityDetail>(`/api/v1/entities/${id}`),
  createEntity: (payload: { name: string; kind: EntityKind; aliases?: string[]; link_existing?: boolean }) =>
    request<Entity>("/api/v1/entities", { method: "POST", body: JSON.stringify(payload) }),
  updateEntity: (id: string, payload: { name?: string; kind?: EntityKind; aliases?: string[] }) =>
    request<Entity>(`/api/v1/entities/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  mergeEntity: (id: string, intoId: string) =>
    request<Entity>(`/api/v1/entities/${id}/merge`, { method: "POST", body: JSON.stringify({ into_id: intoId }) }),
  reviewProposals: (proposalIds: string[], action: "approve" | "reject", reason?: string) =>
    request<BatchReviewResult>("/api/v1/proposals/review", {
      method: "POST",
      body: JSON.stringify({ proposal_ids: proposalIds, action, ...(reason ? { reason } : {}) }),
    }),
  dismissSourceProposals: (sourceId: string, reason: string) =>
    request<{ source_id: string; rejected: number }>(`/api/v1/sources/${sourceId}/proposals/dismiss`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  rejectProposal: (id: string, reason: string) =>
    request<Proposal>(`/api/v1/proposals/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  batchRejectProposals: (proposal_ids: string[], reason?: string) =>
    request<{ rejected: number; failed: number; errors: { proposal_id: string; error: string }[] }>("/api/v1/proposals/batch-reject", {
      method: "POST",
      body: JSON.stringify({ proposal_ids, reason: reason ?? "Batch rejected by reviewer" }),
    }),
  evalQuestions: () => request<EvalQuestion[]>("/api/v1/eval/questions"),
  addEvalQuestion: (payload: { question: string; expected_ids?: string[]; expect_abstain?: boolean; note?: string }) =>
    request<EvalQuestion>("/api/v1/eval/questions", { method: "POST", body: JSON.stringify(payload) }),
  deleteEvalQuestion: (id: string) => request<void>(`/api/v1/eval/questions/${id}`, { method: "DELETE" }),
  runEval: (label = "", writeAnswers = false) =>
    request<EvalReport>("/api/v1/eval/run", { method: "POST", body: JSON.stringify({ label, write_answers: writeAnswers }) }),
  evalRuns: () => request<EvalRun[]>("/api/v1/eval/runs"),
  chat: (question: string) =>
    request<ChatResult>("/api/v1/chat", { method: "POST", body: JSON.stringify({ question }) }),
  exportUrl: `${API_URL}/api/v1/export`,
  getWorkspacePolicy: (slug: string = "default") =>
    request<WorkspacePolicy>(`/api/v1/workspaces/${encodeURIComponent(slug)}/policy`),
  updateWorkspacePolicy: (slug: string = "default", policy: Partial<WorkspacePolicy>) =>
    request<WorkspacePolicy>(`/api/v1/workspaces/${encodeURIComponent(slug)}/policy`, {
      method: "PUT",
      body: JSON.stringify(policy),
    }),
  reindexKnowledge: () =>
    request<{ status: string; total_records: number; embedded: number; fts_synced: number }>("/api/v1/knowledge/reindex", {
      method: "POST",
    }),
  previewChatImport: (file: File) => {
    const body = new FormData();
    body.append("file", file);
    return request<ChatImportPreview>("/api/v1/import/chats/preview", {
      method: "POST",
      body,
    });
  },
  importChats: (
    file: File,
    conversationIds: string[],
    includeAssistant: boolean,
    sensitivity: string,
  ) => {
    const body = new FormData();
    body.append("file", file);
    body.append("conversation_ids", JSON.stringify(conversationIds));
    body.append("include_assistant", String(includeAssistant));
    body.append("sensitivity", sensitivity);
    return request<ChatImportResult>("/api/v1/import/chats", {
      method: "POST",
      body,
    });
  },
  exportWorkspace: async (passphrase?: string): Promise<{ blob: Blob; filename: string }> => {
    const session = getSession();
    const token = getToken();
    const headers: Record<string, string> = {};
    if (session) headers["X-Brain-Session"] = session;
    else if (token) headers["X-Brain-Token"] = token;
    const options: RequestInit = { headers };
    if (passphrase !== undefined) {
      options.method = "POST";
      options.headers = { ...headers, "Content-Type": "application/json" };
      options.body = JSON.stringify({ passphrase });
    }
    const response = await fetch(`${API_URL}/api/v1/export`, options);
    if (response.status === 401) throw new Unauthorized(await refusedDetail(response));
    if (!response.ok) throw new Error("Export failed");
    const blob = await response.blob();
    const ext = passphrase ? "oib" : "json";
    const filename = `brain-export-${new Date().toISOString().slice(0, 10)}.${ext}`;
    return { blob, filename };
  },
  previewRestore: (backup: unknown, passphrase?: string) =>
    request<RestorePreview>("/api/v1/restore/preview", {
      method: "POST",
      body: JSON.stringify({ backup, passphrase }),
    }),
  restoreWorkspace: (backup: unknown, passphrase?: string) =>
    request<RestorePreview>("/api/v1/restore", {
      method: "POST",
      body: JSON.stringify({ backup, passphrase, confirm_empty_workspace: true }),
    }),
  previewTransfer: (backup: unknown, passphrase?: string) =>
    request<TransferPreview>("/api/v1/transfer/preview", {
      method: "POST",
      body: JSON.stringify({ backup, passphrase }),
    }),
  transfer: (
    backup: unknown,
    passphrase: string | undefined,
    confirmSourceWorkspace: string,
  ) =>
    request<TransferPreview>("/api/v1/transfer", {
      method: "POST",
      body: JSON.stringify({
        backup,
        passphrase,
        confirm_empty_workspace: true,
        confirm_source_workspace: confirmSourceWorkspace,
      }),
    }),

  // --- Studio ---
  interviews: () => request<InterviewSession[]>("/api/v1/studio/interviews"),
  interview: (id: string) => request<InterviewSessionDetail>(`/api/v1/studio/interviews/${id}`),
  createInterview: (payload: { title: string; topic?: string; person?: string; audience?: string; outcome?: string }) =>
    request<InterviewSession>("/api/v1/studio/interviews", { method: "POST", body: JSON.stringify(payload) }),
  addQuestion: (sessionId: string, questionText: string) =>
    request<InterviewQuestion>(`/api/v1/studio/interviews/${sessionId}/questions`, {
      method: "POST", body: JSON.stringify({ question_text: questionText }),
    }),
  submitResponse: (sessionId: string, questionId: string, responseText: string) =>
    request<InterviewQuestion>(`/api/v1/studio/interviews/${sessionId}/questions/${questionId}/respond`, {
      method: "POST", body: JSON.stringify({ response_text: responseText }),
    }),
  completeInterview: (sessionId: string) =>
    request<InterviewSession>(`/api/v1/studio/interviews/${sessionId}/complete`, { method: "POST" }),

  drafts: () => request<Draft[]>("/api/v1/studio/drafts"),
  draft: (id: string) => request<DraftDetail>(`/api/v1/studio/drafts/${id}`),
  createDraft: (payload: { title: string; intent?: string; audience?: string }) =>
    request<Draft>("/api/v1/studio/drafts", { method: "POST", body: JSON.stringify(payload) }),
  addSection: (draftId: string, payload: { title: string; content: string; knowledge_ids?: string[] }) =>
    request<DraftSection>(`/api/v1/studio/drafts/${draftId}/sections`, {
      method: "POST", body: JSON.stringify(payload),
    }),
  deleteSection: (draftId: string, sectionId: string) =>
    request<void>(`/api/v1/studio/drafts/${draftId}/sections/${sectionId}`, { method: "DELETE" }),
  assembleDraft: (payload: { title: string; intent?: string; audience?: string; knowledge_ids: string[]; include_excerpts?: boolean }) =>
    request<DraftDetail>("/api/v1/studio/drafts/assemble", { method: "POST", body: JSON.stringify(payload) }),
};
