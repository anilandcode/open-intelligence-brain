import type { BrainClient } from "./client";
import type { PersonaDivision, PersonaSummary } from "./api";
import { Conflict, type AgentDefinition, type AgentRun, type AgentWork, type ChannelPolicy, type JobDetail, type OperationsData, type RunDetail, type SyncJob, type TimelineEvent, type ToolPolicy, type ToolPolicyChange, type ToolPolicyCreate, type WebhookTrigger } from "./api";
import type { AgentNote, BatchReviewResult, CapturePayload, Entity, EntityChip, EntityRef, EvalQuestion, EvalReport, EvalRun, Gardening, Source, SourceHit, Proposal, Knowledge, SourceVersion, KnowledgeRevision, InterviewSessionDetail, DraftDetail, DraftSection, McpConnection, ConnectedAccount, Plugin, PluginConnection, StagedAction, WorkspacePolicy, Timeframe, Unanswered } from "./api";

/** An isolated, synthetic workspace. This adapter has no network or token access. */
const demoPlugins: Plugin[] = [
  {
    id: "google-drive",
    name: "Google Drive",
    version: "1.0.0",
    description: "Bring one Drive file or Google Doc into the review queue as plain text.",
    auth_type: "token",
    enabled: true,
    can_ingest: true,
    services: [{ id: "drive", name: "Drive", scopes: ["https://www.googleapis.com/auth/drive.readonly"], enabled: true }],
    tools: [{ name: "GOOGLE_DRIVE_FETCH_DOCUMENT", description: "Read one Drive file by id.", risk: "read", service: "drive", handler: "connector.fetch_document", input_schema: {}, runnable: false }],
  },
  {
    id: "notion",
    name: "Notion",
    version: "1.0.0",
    description: "Bring one Notion page into the review queue.",
    auth_type: "token",
    enabled: false,
    can_ingest: true,
    services: [{ id: "pages", name: "Pages", scopes: ["read_content"], enabled: false }],
    tools: [{ name: "NOTION_FETCH_PAGE", description: "Read one Notion page and its blocks by id.", risk: "read", service: "pages", handler: "connector.fetch_document", input_schema: {}, runnable: false }],
  },
  {
    id: "x",
    name: "X",
    version: "1.0.0",
    description: "Publish to X accounts held by the optional mcp-auth-bridge broker, after approval.",
    auth_type: "bridge",
    enabled: true,
    can_ingest: false,
    services: [{ id: "posts", name: "Posts", scopes: [], enabled: true }],
    tools: [
      { name: "X_CREATE_POST", description: "Publish a post.", risk: "external-send", service: "posts", handler: "bridge.call_tool", input_schema: {}, runnable: false },
      { name: "X_DELETE_POST", description: "Delete a post.", risk: "destructive", service: "posts", handler: "bridge.call_tool", input_schema: {}, runnable: false },
    ],
  },
];

const demoConnection: PluginConnection = {
  id: "sample-connection-1",
  plugin_id: "google-drive",
  alias: "work",
  status: "active",
  scopes: [],
  account_label: "Sample Drive",
  credential_state: "stored",
  health: "connected",
  expires_at: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

export function createDemoClient(): BrainClient {
  const date = () => new Date().toISOString();
  let sequence = 10;
  const id = (kind: string) => `sample-${kind}-${++sequence}`;
  const copy = <T,>(value: T): T => structuredClone(value);
  const sources: Source[] = [
    { id: "sample-source-1", title: "Customer onboarding interview", kind: "interview", sensitivity: "internal", content: "Assign one named owner for the first customer week. Keep the handoff short and send a written recap after every setup call.", created_at: date(), proposal_count: 2, current_version: 1, content_hash: "sample-hash-onboarding" },
    { id: "sample-source-2", title: "Product decision notes", kind: "note", sensitivity: "private", content: "Record the rationale behind each product decision. Review proposed knowledge before agents reuse it. Source evidence must travel with the final context pack.", created_at: date(), proposal_count: 2, current_version: 1, content_hash: "sample-hash-decisions" },
  ];
  const proposals: Proposal[] = sources.map((s, i) => ({ id: `sample-proposal-${i+1}`, source_id: s.id, source_title: s.title, type: i ? "principle" : "lesson", statement: i ? "Review proposed knowledge before agents reuse it." : "Send a written recap after every setup call.", rationale: "A candidate interpretation of the original interview, awaiting human review.", source_excerpt: s.content, status: "proposed", critic_notes: "Synthetic extraction. Inspect the evidence before approving.", summary: "Candidate extracted from the interview, awaiting review.", tags: '["setup", "handoff"]', entities: [{ name: i ? "Product team" : "Customer onboarding", kind: i ? "project" : "topic" }], created_at: date() }));
  const entities: Entity[] = [
    { id: "sample-entity-1", name: "Customer onboarding", kind: "topic", aliases: [], item_count: 0 },
    { id: "sample-entity-2", name: "Product team", kind: "project", aliases: [], item_count: 0 },
  ];
  const knowledge: Knowledge[] = sources.map((s, i) => ({ entities: [{ id: entities[i].id, name: entities[i].name, kind: entities[i].kind }], id: `sample-knowledge-${i+1}`, proposal_id: `sample-approved-${i+1}`, source_id: s.id, source_title: s.title, type: i ? "decision" : "lesson", statement: i ? "Record the rationale behind each product decision." : "Assign one named owner for the first customer week.", rationale: "Approved sample knowledge with preserved original evidence.", source_excerpt: s.content, status: "canonical", version: 1, approved_at: date(), revision_count: 1, stale: false, conflict_ids: [] }));
  const replacedAt = date();
  const earlierApproval = new Date(Date.now() - 86_400_000).toISOString();
  const supersededKnowledge: Knowledge[] = [{
    ...knowledge[0],
    id: "sample-knowledge-old",
    proposal_id: "sample-approved-old",
    statement: "The first customer week needs one named owner.",
    rationale: "An earlier sample requirement was replaced.",
    source_excerpt: sources[0].content.split(/(?<=[.!?])\s+/)[0],
    status: "superseded",
    approved_at: earlierApproval,
    valid_from: earlierApproval,
    valid_to: replacedAt,
    superseded_by: knowledge[0].id,
  }];
  const allKnowledge = () => [...knowledge, ...supersededKnowledge];
  const versions = new Map<string, SourceVersion[]>(sources.map(s => [s.id, [{ id: `${s.id}-v1`, source_id: s.id, version: 1, content_hash: s.content_hash, content: s.content, parser_version: "sample", change_note: "Original sample", created_at: s.created_at, span_count: 1, proposal_count: s.proposal_count }]]));
  const proposalVersions = new Map(proposals.map(p => [p.id, `${p.source_id}-v1`]));
  const revisions = new Map<string, KnowledgeRevision[]>(allKnowledge().map(k => [k.id, [{ id: `${k.id}-r1`, knowledge_id: k.id, revision: 1, statement: k.statement, rationale: k.rationale, source_id: k.source_id, source_version_id: `${k.source_id}-v1`, source_span_id: null, source_excerpt: k.source_excerpt, change_note: "Sample approval", approved_at: k.approved_at }]]));
  const interviews: InterviewSessionDetail[] = [{ id: "sample-interview-1", workspace_id: "sample-workspace", title: "A better first customer week", topic: "Onboarding", person: "Sample product lead", audience: "Customer success", outcome: "Understand handoff decisions", status: "active", source_id: null, created_at: date(), completed_at: null, question_count: 1, response_count: 0, extracted_count: 0, questions: [{ id: "sample-question-1", session_id: "sample-interview-1", ordinal: 1, question_text: "What makes a customer handoff work well?", response_text: "", extracted: false, created_at: date() }] }];
  const drafts: DraftDetail[] = [];
  const connections: McpConnection[] = [{ id: "sample-mcp-1", client_id: "", client_name: "", source_kind: "api_key", principal_preview: "owner…demo", role: "owner", user_agent: "Antigravity/1.0 (sample)", access_count: 3, first_seen: date(), last_seen: date(), status: "active" }];
  const events = [{ id: id("event"), action: "knowledge.approved", detail: "Synthetic onboarding knowledge approved for this demo", created_at: date() }];
  function event(action: string, detail: string) { events.unshift({ id: id("event"), action, detail, created_at: date() }); }
  function find<T extends {id: string}>(items: T[], key: string): T { const item = items.find(x => x.id === key); if (!item) throw new Error("Sample record not found."); return item; }
  function capture(payload: Pick<Source, "title" | "kind" | "sensitivity" | "content">) {
    const s: Source = { ...payload, id: id("source"), created_at: date(), proposal_count: 1, current_version: 1, content_hash: id("hash") };
    sources.unshift(s);
    versions.set(s.id, [{ id: `${s.id}-v1`, source_id: s.id, version: 1, content_hash: s.content_hash, content: s.content, parser_version: "sample", change_note: "Original sample capture", created_at: date(), span_count: 1, proposal_count: 1 }]);
    proposals.unshift({ id: id("proposal"), source_id: s.id, source_title: s.title, type: "lesson", statement: s.content.split(/[.!?]/)[0], rationale: "Sample extraction only; review before reuse.", source_excerpt: s.content, status: "proposed", critic_notes: "Demo extraction uses the opening sentence, without an AI service.", summary: "Opening sentence captured as a candidate.", tags: '["demo"]', created_at: date() });
    proposalVersions.set(proposals[0].id, `${s.id}-v1`);
    event("source.captured", s.title); return copy(s);
  }
  function makeDraft(payload: {title: string; intent?: string; audience?: string}): DraftDetail {
    const d: DraftDetail = { ...payload, intent: payload.intent ?? "brief", audience: payload.audience ?? "Team", id: id("draft"), workspace_id: "sample-workspace", status: "draft", created_at: date(), updated_at: date(), section_count: 0, citation_count: 0, sections: [] }; drafts.unshift(d); return d;
  }
  function section(d: DraftDetail, payload: {title: string; content: string; knowledge_ids?: string[]}): DraftSection {
    const atoms = (payload.knowledge_ids ?? []).map(key => find(knowledge, key));
    const s: DraftSection = { id: id("section"), draft_id: d.id, ordinal: d.sections.length+1, title: payload.title, content: payload.content, created_at: date(), citations: atoms.map(k => ({ id: id("citation"), section_id: "", knowledge_id: k.id, created_at: date() })), knowledge_items: atoms.map(k => ({id: k.id, statement: k.statement, type: k.type, source_excerpt: k.source_excerpt})) };
    s.citations.forEach(c => c.section_id = s.id); d.sections.push(s); d.section_count = d.sections.length; d.citation_count += atoms.length; return s;
  }
  const evalQuestions: EvalQuestion[] = [];
  const flags = (k: Knowledge) => ({ due_for_review: !!k.review_by && new Date(k.review_by) <= new Date(), expired: !!k.expires_at && new Date(k.expires_at) <= new Date() });
  const dated = (dates?: { as_of?: string | null; review_by?: string | null; expires_at?: string | null }) => { const frame = { as_of: dates?.as_of ?? null, review_by: dates?.review_by ?? null, expires_at: dates?.expires_at ?? null }; return { ...frame, ...flags(frame as Knowledge) }; };
  const evalRuns: EvalRun[] = [];
  const unanswered: Unanswered[] = [];
  const toolPolicies: ToolPolicy[] = [];
  const questionKey = (q: string) => q.toLowerCase().split(/\W+/).filter(t => t.length > 2 && !["the","and","what","who","how","our","for","does","with"].includes(t)).sort().join(" ");
  const notes: AgentNote[] = [{ id: "sample-note-1", author: "obk_agent…", topic: "renewal research", content: "Three customers asked about multi-year renewal pricing this week; check whether the discount cap applies to them.", sensitivity: "private", created_at: date(), expires_at: new Date(Date.now() + 6 * 86_400_000).toISOString(), promoted_source_id: null, promoted_at: null }];

  const entityByName = (name: string) => entities.find(e => e.name.toLowerCase() === name.toLowerCase() || e.aliases.some(a => a.toLowerCase() === name.toLowerCase()));
  const chipsFor = (refs: (EntityRef | EntityChip)[]): EntityChip[] => refs.map(ref => {
    const existing = entityByName(ref.name) ?? (() => { const created: Entity = { id: id("entity"), name: ref.name, kind: ref.kind as Entity["kind"], aliases: [], item_count: 0 }; entities.push(created); return created; })();
    return { id: existing.id, name: existing.name, kind: existing.kind };
  });
  const linkedTo = (entityId: string) => knowledge.filter(k => k.status === "canonical" && (k.entities ?? []).some(chip => chip.id === entityId));
  const entityView = (e: Entity): Entity => ({ ...copy(e), item_count: linkedTo(e.id).length });
  const policies = new Map<string, ChannelPolicy>();
  const sampleJobs: JobDetail[] = [{
    job: {
      id: "sample-job-1", workspace_id: "sample-workspace", title: "Prepare the onboarding handoff",
      goal: "Draft a handoff for the first week of customer onboarding.", status: "active",
      sensitivity: "internal", version: 2, created_by_client: "claude-code", created_by_actor: "Demo workspace",
      last_client: "codex", last_actor: "Demo workspace", created_at: date(), updated_at: date(),
    },
    latest_checkpoint: {
      id: "sample-checkpoint-1", job_id: "sample-job-1", version: 2, client: "codex", actor: "Demo workspace",
      created_at: date(), summary: "Collected first-week guidance and drafted the kickoff outline.",
      next_steps: ["Confirm the first-week owner."], decisions: ["Keep the handoff to one page."],
      open_questions: ["Who will send the first recap?"], unreviewed_drafts: ["Draft: send the kickoff agenda a day early."], metadata: {},
    },
    artifacts: [{
      id: "sample-artifact-1", job_id: "sample-job-1", checkpoint_version: 2, kind: "note", title: "Kickoff outline",
      content: "Confirm the owner, timeline, and recap.", uri: null, sensitivity: "internal",
      client: "codex", actor: "Demo workspace", created_at: date(),
    }],
  }];
  function sampleJob(key: string) {
    const detail = sampleJobs.find(row => row.job.id === key);
    if (!detail) throw new Error("Sample job unavailable.");
    return detail;
  }
  const sampleAgents: AgentDefinition[] = ([
    ["researcher", "Researcher", "Finds approved evidence for each part of a question and abstains when nothing answers it.", ["knowledge_read"], [], 4],
    ["summarizer", "Summarizer", "Writes a cited handoff draft from the evidence.", ["knowledge_read", "job_draft"], ["researcher"], 2],
    ["verifier", "Verifier", "Re-checks every claim in a draft against the evidence as it stands now.", ["knowledge_read"], ["summarizer"], 2],
  ] as const).map(([key, name, description, tools, requires, step_budget]) => ({
    key, name, description, version: 1, builtin: true, enabled: true, capabilities: [], tool_classes: [...tools],
    forbidden_tool_classes: ["approval", "canonical_write", "external_write"], max_sensitivity: "private",
    step_budget, requires: [...requires], external_allowed: key !== "verifier",
  }));
  const personaDivisions: PersonaDivision[] = [
    { key: "product", label: "Product", color: "#D946EF", icon: "Box", count: 1 },
    { key: "research", label: "Research", color: "#7C3AED", icon: "Search", count: 1 },
  ];
  const personas: PersonaSummary[] = [
    { slug: "product-manager", name: "Product Manager", division: "product", description: "Turns customer evidence into product priorities.",
      vibe: "Start with the customer.", color: "#D946EF", emoji: "📦", tool_classes: ["knowledge_read", "job_draft"] },
    { slug: "research-specialist", name: "Research Specialist", division: "research", description: "Finds and compares evidence.",
      vibe: "Make uncertainty explicit.", color: "#7C3AED", emoji: "🔎", tool_classes: ["knowledge_read"] },
  ];
  function sampleAgentRun(base: Pick<AgentRun, "id" | "question"> & Partial<AgentRun>): AgentRun {
    return {
      job_id: "sample-job-1", parent_run_id: null, ordinal: 0, agent_key: "orchestrator", agent_version: 1,
      status: "completed", stop_reason: "done", max_sensitivity: "internal", requested_by: "Demo workspace", client: "codex",
      step_budget: 24, steps_used: 0, time_budget_seconds: 120, spend_budget: 20000, spend_used: 0, fanout_budget: 3,
      max_attempts: 3, attempt_count: 1, created_at: date(), started_at: date(), finished_at: date(),
      routing: {}, output: {}, attempts: [], children: [], ...base,
    };
  }
  function sampleChild(parent: string, ordinal: number, agent_key: string, summary: string, extra: Partial<AgentRun> = {}): AgentRun {
    return sampleAgentRun({
      id: `${parent}-${agent_key}`, question: "", parent_run_id: parent, ordinal, agent_key, steps_used: 1, step_budget: 4,
      attempts: [{ number: 1, worker_id: "worker-1", status: "completed", detail: "done", steps: [{ tool: agent_key === "researcher" ? "search_knowledge" : agent_key === "summarizer" ? "draft" : "verify", summary, cost: 120 }], started_at: date(), finished_at: date() }],
      ...extra,
    });
  }
  const sampleEvidence = {
    knowledge_id: "sample-knowledge-1", statement: "Customer onboarding starts with a kickoff call in the first week.",
    source_id: "sample-source-1", source_title: "Onboarding playbook", excerpt: "Every new customer gets a kickoff call in week one.",
  };
  const stamp = (seconds: number) => new Date(Date.parse("2026-01-12T09:30:00Z") + seconds * 1000).toISOString();
  const subRun = (ordinal: number, question: string, extra: Partial<AgentRun>): AgentRun => sampleAgentRun({
    id: `sample-run-3-researcher-${ordinal}`, question, parent_run_id: "sample-run-3-researcher", ordinal, agent_key: "researcher",
    depth: 2, steps_used: 1, step_budget: 4, ...extra,
  });
  const agentRuns: AgentRun[] = [
    sampleAgentRun({
      id: "sample-run-3", question: "Which regions get the Quartz rollout first, and who signs off the budget?", client: "claude-code",
      status: "running", stop_reason: "", finished_at: null, steps_used: 2, spend_used: 240, parallelism: 4,
      routing: {
        requested: "auto", plan: ["researcher", "summarizer", "verifier"], rule: "default_pipeline",
        reason: "Research, draft and verify is the default for an open request.", fallbacks: [],
        parallel: { sub_runs: 2, parallelism: 4 }, external: { agents: ["summarizer"], client: "codex", claim_timeout_seconds: null },
      },
      children: [
        sampleChild("sample-run-3", 0, "researcher", "Merged 2 sub-runs: 2 evidence item(s).", {
          steps_used: 2,
          attempts: [{ number: 1, worker_id: "worker-1", status: "completed", detail: "done", steps: [{ tool: "merge_sub_runs", summary: "Merged 2 sub-runs: 2 evidence item(s).", cost: 0 }], started_at: stamp(0), finished_at: stamp(1.3) }],
          children: [
            subRun(0, "Which regions get the Quartz rollout first", { attempts: [{ number: 1, worker_id: "worker-1", status: "completed", detail: "done", steps: [{ tool: "search_knowledge", summary: "1 grounded item(s) for: which regions get the Quartz rollout first", cost: 130 }], started_at: stamp(0), finished_at: stamp(1.2) }] }),
            subRun(1, "who signs off the budget", { attempts: [{ number: 1, worker_id: "worker-1", status: "completed", detail: "done", steps: [{ tool: "search_knowledge", summary: "1 grounded item(s) for: who signs off the budget", cost: 110 }], started_at: stamp(0.1), finished_at: stamp(1.3) }] }),
          ],
        }),
        sampleAgentRun({
          id: "sample-run-3-summarizer", question: "", parent_run_id: "sample-run-3", ordinal: 1, agent_key: "summarizer", status: "running",
          stop_reason: "", finished_at: null, step_budget: 4, executor: "external", assigned_client: "codex", leased_by: "ext:codex-1",
          progress: "Drafting two cited claims", heartbeat_at: stamp(20),
          attempts: [{ number: 1, worker_id: "ext:codex-1", status: "running", detail: "", steps: [], started_at: stamp(2), finished_at: null }],
        }),
        sampleAgentRun({
          id: "sample-run-3-verifier", question: "", parent_run_id: "sample-run-3", ordinal: 2, agent_key: "verifier", status: "pending",
          stop_reason: "", started_at: null, finished_at: null, attempt_count: 0, step_budget: 4,
        }),
      ],
    }),
    sampleAgentRun({
      id: "sample-run-1", question: "Draft a handoff for the first week of customer onboarding; who sends the first recap?",
      steps_used: 4, spend_used: 410,
      routing: { requested: "auto", plan: ["researcher", "summarizer", "verifier"], rule: "default_pipeline", reason: "Research, draft and verify is the default for an open request.", fallbacks: [] },
      output: {
        verdict: "pass", abstained: false,
        claims: [{ text: sampleEvidence.statement, knowledge_ids: [sampleEvidence.knowledge_id], status: "verified" }],
        verified_draft: `- ${sampleEvidence.statement} [${sampleEvidence.knowledge_id}]`,
        evidence: [sampleEvidence], open_questions: ["who sends the first recap"],
      },
      children: [
        sampleChild("sample-run-1", 0, "researcher", "1 grounded item(s) for: first week of customer onboarding", { steps_used: 2, attempt_count: 2, attempts: [
          { number: 1, worker_id: "worker-1", status: "abandoned", detail: "Worker stopped; lease expired.", steps: [], started_at: date(), finished_at: date() },
          { number: 2, worker_id: "worker-2", status: "completed", detail: "done", steps: [{ tool: "search_knowledge", summary: "1 grounded item(s) for: first week of customer onboarding", cost: 150 }, { tool: "search_knowledge", summary: "No approved evidence for: who sends the first recap", cost: 60 }], started_at: date(), finished_at: date() },
        ] }),
        sampleChild("sample-run-1", 1, "summarizer", "Drafted 1 cited claim(s) (deterministic)."),
        sampleChild("sample-run-1", 2, "verifier", "1 of 1 claim(s) verified."),
      ],
    }),
    sampleAgentRun({
      id: "sample-run-2", question: "Find evidence for the renewal discount policy.", client: "claude-code", status: "completed",
      steps_used: 1, spend_used: 40,
      routing: { requested: "auto", plan: ["researcher"], rule: "lookup", reason: "The request asks for evidence only.", fallbacks: [] },
      output: { verdict: "none", abstained: true, claims: [], evidence: [], open_questions: ["Find evidence for the renewal discount policy."] },
      children: [sampleChild("sample-run-2", 0, "researcher", "No approved evidence for: renewal discount policy")],
    }),
  ];
  const runs: RunDetail[] = [];
  function sampleRun(key: string) {
    const run = runs.find(row => row.turn.id === key);
    if (!run) throw new Error("Sample run unavailable.");
    return run;
  }

  const client: BrainClient = {
    listAgentDefinitions: async () => copy(sampleAgents),
    listPersonaDivisions: async () => copy(personaDivisions),
    listPersonas: async ({ q = "", division, limit = 50, offset = 0 } = {}) => {
      const needle = q.trim().toLowerCase();
      return copy(personas.filter(persona => (!division || persona.division === division)
        && [persona.slug, persona.name, persona.division, persona.description, persona.vibe]
          .some(value => value.toLowerCase().includes(needle))).slice(offset, offset + limit));
    },
    getPersona: async (slug, { task, job_id } = {}) => {
      const persona = personas.find(row => row.slug === slug);
      if (!persona) throw new Error("Persona not found");
      const prompt = `# ${persona.name}\n\n${persona.description}`;
      const brain_guidance = "## Open Brain handoff\n\nRead approved context through Open Brain MCP, keep work in scratchpad or checkpoints, and leave proposals and staged external writes for human approval.";
      const handoff = [task && `Task: ${task}`, job_id && `Job ID: ${job_id}`].filter(Boolean);
      const rendered_prompt = [prompt, brain_guidance, ...(handoff.length ? [["## Task handoff", ...handoff].join("\n")] : [])].join("\n\n");
      return copy({ ...persona, prompt, brain_guidance, rendered_prompt });
    },
    updateAgentDefinition: async (key, change) => {
      const agent = sampleAgents.find(row => row.key === key);
      if (!agent) throw new Error("Agent unavailable.");
      Object.assign(agent, change);
      return copy(agent);
    },
    listAgentWork: async (limit = 30) => {
      const rows: AgentWork[] = [];
      const walk = (run: AgentRun, root: AgentRun) => {
        if (run.executor === "external" && (run.status === "pending" || run.status === "running")) rows.push({
          work_id: run.id, run_id: root.id, job_id: run.job_id, agent: run.agent_key, question: run.question || root.question,
          state: run.status === "running" ? "claimed" : "offered", assigned_client: run.assigned_client ?? null,
          worker: run.leased_by ?? null, attempt_count: run.attempt_count, max_attempts: run.max_attempts,
          offered_at: run.created_at, lease_expires_at: null, heartbeat_at: run.heartbeat_at ?? null, progress: run.progress ?? "",
        });
        run.children.forEach(child => walk(child, root));
      };
      agentRuns.forEach(run => walk(run, run));
      return copy(rows.slice(0, limit));
    },
    listAgentRuns: async (limit = 30) => copy(agentRuns.slice(0, limit)),
    inspectAgentRun: async key => {
      const run = agentRuns.find(row => row.id === key);
      if (!run) throw new Error("Sample agent run unavailable.");
      return copy(run);
    },
    dispatchAgentRun: async ({ job_id, question, agent = "auto", client: label = "web", external_agents = [], external_client }) => {
      const goal = question?.trim() || sampleJob(job_id).job.goal;
      const requested = agent === "auto" || agent === "pipeline" ? ["researcher", "summarizer", "verifier"] : [...sampleAgents.find(row => row.key === agent)!.requires.flatMap(key => [...sampleAgents.find(row => row.key === key)!.requires, key]), agent];
      const plan = [...new Set(requested)].filter(key => sampleAgents.find(row => row.key === key)?.enabled);
      const fallbacks = [...new Set(requested)].filter(key => !plan.includes(key)).map(key => `${key} is disabled in this workspace; its step was skipped.`);
      const offered = external_agents.filter(key => plan.includes(key) && sampleAgents.find(row => row.key === key)?.external_allowed);
      for (const key of external_agents) if (plan.includes(key) && !offered.includes(key)) fallbacks.push(`${key} is kept built in for this workspace; it was not offered to outside workers.`);
      const run = sampleAgentRun({
        id: id("sample-run"), job_id, question: goal, client: label, status: "pending", stop_reason: "", steps_used: 0,
        started_at: null, finished_at: null, attempt_count: 0,
        routing: {
          requested: agent, plan, rule: agent === "auto" ? "default_pipeline" : "explicit_agent", reason: agent === "auto" ? "Research, draft and verify is the default for an open request." : `The caller asked for ${agent}.`, fallbacks,
          ...(offered.length ? { external: { agents: offered, client: external_client ?? null, claim_timeout_seconds: null } } : {}),
        },
      });
      run.children = plan.map((key, ordinal) => sampleAgentRun({
        id: `${run.id}-${key}`, question: goal, parent_run_id: run.id, ordinal, agent_key: key, status: "pending", stop_reason: "",
        started_at: null, finished_at: null, attempt_count: 0, step_budget: 4,
        ...((offered as string[]).includes(key) ? { executor: "external" as const, assigned_client: external_client ?? null } : {}),
      }));
      agentRuns.unshift(run);
      return copy(run);
    },
    cancelAgentRun: async key => {
      const run = agentRuns.find(row => row.id === key);
      if (!run) throw new Error("Sample agent run unavailable.");
      for (const row of [run, ...run.children, ...run.children.flatMap(child => child.children)]) {
        if (row.status === "pending" || row.status === "running") Object.assign(row, { status: "canceled", stop_reason: "Canceled by Demo workspace", finished_at: date() });
      }
      return copy(run);
    },
    listJobs: async (limit = 30) => copy(sampleJobs.slice(0, limit).map(detail => detail.job)),
    timeline: async ({ job_id, event_type, since, until, clock = "occurred_at", limit = 50 } = {}) => {
      const available = job_id === undefined ? sampleJobs : [sampleJob(job_id)];
      const items = available.flatMap(({ job, latest_checkpoint }) => {
        const base = {
          job_id: job.id, sensitivity: job.sensitivity, actor: job.created_by_actor,
          source_id: null, source_version_id: null, source_span_id: null, span_start: null, span_end: null,
          source_excerpt: null, knowledge_id: null, revision_id: null,
        };
        const events: TimelineEvent[] = [{
          ...base, id: job.id, event_type: "job_created", client: job.created_by_client,
          occurred_at: job.created_at, recorded_at: job.created_at, summary: job.title,
        }];
        if (job.id === "sample-job-1") {
          const item = knowledge[0];
          events.push({
            ...base, id: "demo-evidence", event_type: "source", client: "claude-code", source_id: item.source_id,
            summary: "Customer interview captured after the call.",
            occurred_at: new Date(Date.parse(job.created_at) - 86_400_000).toISOString(), recorded_at: job.created_at,
          }, {
            ...base, id: "demo-approval", event_type: "approval", client: null,
            occurred_at: job.created_at, recorded_at: job.created_at, summary: item.statement,
            source_id: item.source_id, source_version_id: `${item.source_id}-v1`, source_excerpt: item.source_excerpt,
            knowledge_id: item.id, revision_id: `${item.id}-r1`,
          });
        }
        if (latest_checkpoint) events.push({
          ...base, id: latest_checkpoint.id, event_type: "checkpoint", client: latest_checkpoint.client,
          occurred_at: latest_checkpoint.created_at, recorded_at: latest_checkpoint.created_at, summary: latest_checkpoint.summary,
        });
        return events;
      });
      return copy(items.filter(item => (!event_type || item.event_type === event_type) &&
        (!since || item[clock] >= since) && (!until || item[clock] < until))
        .sort((a, b) => a[clock].localeCompare(b[clock])).slice(-limit));
    },
    createJob: async ({ title, goal, client: label = "api", sensitivity = "internal" }) => {
      const job: JobDetail["job"] = {
        id: id("job"), workspace_id: "sample-workspace", title, goal, status: "active", sensitivity, version: 1,
        created_by_client: label, created_by_actor: "Demo workspace", last_client: label,
        last_actor: "Demo workspace", created_at: date(), updated_at: date(),
      };
      sampleJobs.unshift({ job, latest_checkpoint: null, artifacts: [] });
      return copy(job);
    },
    inspectJob: async key => copy(sampleJob(key)),
    resumeJob: async (key, { limit = 8, max_chars = 6000 } = {}) => {
      const detail = sampleJob(key);
      const canonical_knowledge = knowledge.filter(item => item.status === "canonical" &&
        item.source_id === "sample-source-1" && /onboarding/i.test(detail.job.goal)).slice(0, limit).map(item => ({
        knowledge_id: item.id, type: item.type, statement: item.statement, rationale: item.rationale, source_id: item.source_id,
        source_title: item.source_title, source_excerpt: item.source_excerpt, revision_count: item.revision_count,
        stale: item.stale, inferred: !!item.inferred, valid_from: item.valid_from ?? null, valid_to: item.valid_to ?? null,
        superseded_by: item.superseded_by ?? null, tags: item.tags ?? [], entities: (item.entities ?? []).map(entity => entity.name),
        as_of: item.as_of ?? null, ...flags(item),
      }));
      const checkpoint = detail.latest_checkpoint;
      const unreviewed_drafts = checkpoint?.unreviewed_drafts ?? [];
      const brief = [
        ["Job goal", detail.job.goal], ["Working state (unreviewed)", checkpoint
          ? [checkpoint.summary, ...checkpoint.next_steps, ...checkpoint.decisions, ...checkpoint.open_questions].join("\n") : "No checkpoint yet."],
        ["Approved canonical knowledge", canonical_knowledge.map(item => `[${item.knowledge_id}] ${item.statement}`).join("\n")],
        ["Artifacts (unreviewed)", detail.artifacts.map(item => item.title).join("\n")], ["Unreviewed drafts", unreviewed_drafts.join("\n")],
      ].map(([heading, body]) => `## ${heading}\n${(body || "None.").slice(0, Math.floor((max_chars - 160) / 5))}`).join("\n\n");
      return copy({ ...detail, canonical_knowledge, owner_profile: null, unreviewed_drafts, brief });
    },
    checkpointJob: async (key, {
      expected_version, summary, client: label = "api", status, next_steps = [], decisions = [], open_questions = [],
      unreviewed_drafts = [], metadata = {}, artifacts = [],
    }) => {
      const detail = sampleJob(key);
      const job = detail.job;
      if (job.version !== expected_version) throw new Conflict(copy({ current_version: job.version, latest_checkpoint: detail.latest_checkpoint }));
      job.version++;
      job.status = status ?? job.status;
      job.last_client = label;
      job.updated_at = date();
      detail.latest_checkpoint = {
        id: id("checkpoint"), job_id: key, version: job.version, client: label, actor: job.last_actor, created_at: job.updated_at,
        summary, next_steps, decisions, open_questions, unreviewed_drafts, metadata,
      };
      detail.artifacts.unshift(...artifacts.map(({ kind, title, content = "", uri = null, sensitivity = "internal" }) => ({
        id: id("artifact"), job_id: key, checkpoint_version: job.version, client: label, actor: job.last_actor,
        created_at: job.updated_at, kind, title, content, uri, sensitivity,
      })));
      sampleJobs.splice(sampleJobs.indexOf(detail), 1);
      sampleJobs.unshift(detail);
      return copy(detail);
    },
    operations: async (bucket, offset = 0, limit = 30) => {
      const counts: OperationsData["counts"] = {};
      for (const run of runs) counts[run.bucket] = (counts[run.bucket] ?? 0) + 1;
      return {
        counts, runs: copy(runs.filter(run => !bucket || run.bucket === bucket).slice(offset, offset + limit)),
        worker_checked_at: null, worker_online: false, can_execute: true, can_verify: true,
        pending_actions: (await client.stagedActions()).filter(action => action.status === "PENDING").length,
      };
    },
    runDetail: async key => copy(sampleRun(key)),
    assignGoal: async ({ goal, due_date, request_id }) => {
      const turn_id = "sample-" + request_id;
      if (runs.some(row => row.turn.id === turn_id)) return { turn_id };
      const words = goal.toLowerCase().split(/\W+/).filter(word => word.length > 3);
      const evidence = knowledge.find(item => words.some(word => item.statement.toLowerCase().includes(word)));
      runs.unshift({
        goal, due_date, owner: "Demo workspace", evidence: evidence ?? null,
        bucket: evidence ? "needs_me" : "blocked", verified_at: null, verified_by: null,
        turn: {
          id: turn_id, channel: "Ask", action: "answer", status: "completed",
          reason: "Sample keyword lookup", stop_reason: "plan_complete",
          steps_used: 1, step_budget: 2, updated_at: date(), plan: ["search_knowledge"],
          steps: [{ id: id("step"), kind: "tool", tool: "search_knowledge", created_at: date(),
            summary: evidence ? "Found sample evidence." : "No matching sample knowledge." }],
        },
      });
      return { turn_id };
    },
    verifyGoal: async key => {
      const run = sampleRun(key);
      if (!run.evidence) throw new Error("No matching sample knowledge.");
      run.bucket = "verified";
      run.verified_at = date();
      run.verified_by = "Demo workspace";
    },
    stopTurn: async () => { throw new Error("Sample runs finish immediately."); },
    channelPolicies: async () => copy([...policies.values()]),
    setChannelPolicy: async policy => {
      policies.set(policy.channel, copy(policy));
      return copy(policy);
    },
    authStatus: async () => ({ sign_in_available: false, provider: null }),
    claimLocalToken: async () => {
      throw new Error("Local access links are not available in the isolated demo.");
    },
    connectedAccounts: async () => [
      {
        connected_account_id: "sample-account-1",
        toolkit_slug: "x",
        alias: "personal-x",
        provider_account_id: "sample-x-user",
        display_name: "Sample account",
        status: "ACTIVE",
        expires_at: null,
        credential_state: "present",
      } satisfies ConnectedAccount,
    ],
    startConnectionLink: async () => ({ authorization_url: "https://example.com/authorize", session_uri: "su_sample" }),
    renameConnection: async (accountId: string, alias: string) => ({ connected_account_id: accountId, alias }),
    appConfig: async () => ({ redirect_uri: "https://bridge.trulyagentic.io/oauth/callback" }),
    setAppCredentials: async (toolkitSlug: string, clientId: string, _secret: string | null, environment: string, scopes: string | null) => ({
      toolkit_slug: toolkitSlug,
      client_id: clientId,
      environment,
      scopes,
      saved: true,
    }),
    verifyOAuthSession: async () => ({ connected_account_id: "sample-account-1", status: "ACTIVE" }),
    plugins: async () => demoPlugins,
    mcpCatalog: async () => ({ entries: [] }),
    connectMcpCatalog: async () => {
      throw new Error("Sample data cannot connect a real MCP server.");
    },
    pluginOAuthApp: async () => ({
      source: "none",
      client_id: null,
      has_secret: false,
      redirect_uri: "",
      scopes: [],
      setup: null,
    }),
    savePluginOAuthApp: async (_pluginId: string, payload: { client_id: string; client_secret?: string }) => ({
      source: "console",
      client_id: payload.client_id,
      has_secret: Boolean(payload.client_secret),
      redirect_uri: "",
      scopes: [],
      setup: null,
    }),
    deletePluginOAuthApp: async () => undefined,
    vaultStatus: async () => ({
      active_kid: null,
      keys: [],
      entries_by_kid: {},
      legacy_entries: 0,
      key_source: "none",
    }),
    mcpServers: async () => {
      throw new Error("Sample data cannot manage live MCP servers.");
    },
    createMcpServer: async () => {
      throw new Error("Sample data cannot manage live MCP servers.");
    },
    updateMcpServer: async () => {
      throw new Error("Sample data cannot manage live MCP servers.");
    },
    deleteMcpServer: async () => {
      throw new Error("Sample data cannot manage live MCP servers.");
    },
    refreshMcpServer: async () => {
      throw new Error("Sample data cannot manage live MCP servers.");
    },
    updateMcpServerTool: async () => {
      throw new Error("Sample data cannot manage live MCP tools.");
    },
    enableMcpServerTools: async (_serverId: string, scope: "read" | "all") => ({
      scope,
      enabled: 0,
      skipped_screened: 0,
      skipped_out_of_scope: 0,
      skipped_changed: 0,
    }),
    updatePlugin: async (pluginId: string, change: { enabled?: boolean; services?: string[] }) => {
      const plugin = demoPlugins.find((row) => row.id === pluginId)!;
      return {
        ...plugin,
        enabled: change.enabled ?? plugin.enabled,
        services: plugin.services.map((service) => ({ ...service, enabled: change.services ? change.services.includes(service.id) : service.enabled })),
      };
    },
    pluginConnections: async (pluginId: string) => (pluginId === "google-drive" ? [demoConnection] : []),
    savePluginConnection: async (pluginId: string, payload: { alias: string }) => ({ ...demoConnection, plugin_id: pluginId, alias: payload.alias }),
    revokePluginConnection: async () => undefined,
    startPluginOAuth: async (): Promise<{ authorize_url: string }> => {
      throw new Error("Sample data cannot connect a real account.");
    },
    syncJobs: async (): Promise<SyncJob[]> => [],
    createSyncJob: async (): Promise<SyncJob> => {
      throw new Error("Sample data cannot sync a real account.");
    },
    runSyncJob: async (): Promise<SyncJob> => {
      throw new Error("Sample data cannot sync a real account.");
    },
    startSyncJobPush: async (): Promise<SyncJob> => {
      throw new Error("Sample data cannot configure provider push notifications.");
    },
    stopSyncJobPush: async () => undefined,
    deleteSyncJob: async () => undefined,
    webhooks: async (): Promise<WebhookTrigger[]> => [],
    createWebhook: async () => {
      throw new Error("Sample data cannot create a live webhook.");
    },
    deleteWebhook: async () => undefined,
    stagedActions: async () => [
      {
        id: "sample-action-1",
        tool_name: "X_CREATE_POST",
        plugin_id: "x",
        risk: "external-send",
        account_alias: "personal-x",
        payload: { text: "Sample staged post" },
        status: "PENDING",
        result_urn: "",
        error: "",
        created_at: date(),
        decided_at: null,
      } satisfies StagedAction,
    ],
    stageAction: async (toolName: string, accountAlias: string, payload: Record<string, unknown>, connectionId?: string) => ({
      id: "sample-action-2",
      tool_name: toolName,
      account_alias: accountAlias,
      connection_id: connectionId,
      payload,
      status: "PENDING",
      result_urn: "",
      error: "",
      created_at: date(),
      decided_at: null,
    }),
    runTool: async () => {
      throw new Error("Sample data cannot call a real account.");
    },
    toolCalls: async () => [],
    toolGrants: async () => [],
    toolPolicies: async () => copy(toolPolicies),
    createToolPolicy: async (payload: ToolPolicyCreate) => {
      const row: ToolPolicy = { ...payload, id: id("tpl"), created_by: "demo-user", created_at: date() };
      toolPolicies.unshift(row);
      return copy(row);
    },
    updateToolPolicy: async (key: string, change: ToolPolicyChange) => {
      const row = find(toolPolicies, key);
      Object.assign(row, change);
      return copy(row);
    },
    deleteToolPolicy: async (key: string) => {
      const index = toolPolicies.findIndex((row) => row.id === key);
      if (index >= 0) toolPolicies.splice(index, 1);
    },
    createToolGrant: async () => {
      throw new Error("Sample data cannot grant real tool access.");
    },
    revokeToolGrant: async () => undefined,
    approveStagedAction: async (id: string) => ({
      id,
      tool_name: "X_CREATE_POST",
      account_alias: "personal-x",
      payload: {},
      status: "EXECUTED",
      result_urn: "urn:sample:post-1",
      error: "",
      created_at: date(),
      decided_at: date(),
    }),
    rejectStagedAction: async (id: string) => ({
      id,
      tool_name: "X_CREATE_POST",
      account_alias: "personal-x",
      payload: {},
      status: "REJECTED",
      result_urn: "",
      error: "",
      created_at: date(),
      decided_at: date(),
    }),
    authNonce: async () => {
      throw new Error("Sign-in is not available in the sample workspace.");
    },
    login: async () => {
      throw new Error("Sign-in is not available in the sample workspace.");
    },
    logout: async () => undefined,
    me: async () => ({
      user: {
        id: "sample-user",
        provider: "demo",
        email: "sample@example.com",
        display_name: "Sample reviewer",
      },
      memberships: [],
    }),
    bootstrap: async () => {
      throw new Error("Claim is not available in the sample workspace.");
    },
    graph: async (includeSuperseded?: boolean) => {
      const records = allKnowledge();
      const documents = sources.map(source => ({
        id: source.id,
        title: source.title,
        summary: source.content.split(/\n/)[0],
        documentType: source.kind,
        createdAt: source.created_at,
        updatedAt: source.created_at,
        memories: records
          .filter(item => item.source_id === source.id && (includeSuperseded || item.status === "canonical"))
          .map(item => ({
            id: item.id,
            memory: item.statement,
            content: item.source_excerpt,
            version: item.version,
            memoryRelations: {},
            valid_from: item.valid_from ?? null,
            valid_to: item.valid_to ?? null,
            superseded_by: item.superseded_by ?? null,
          })),
      })).filter(document => document.memories.length > 0);
      return {
        documents,
        edges: documents.flatMap(document => [
          ...document.memories.map(memory => ({
            source: document.id,
            target: memory.id,
            edgeType: "document",
          })),
          ...document.memories
            .filter(memory => memory.superseded_by)
            .map(memory => ({
              source: memory.id,
              target: memory.superseded_by!,
              edgeType: "updates",
            })),
        ]),
      };
    },
    overview: async () => {
      const proposalsByStatus = {
        proposed: proposals.filter(p => p.status === "proposed").length,
        approved: proposals.filter(p => p.status === "approved").length,
        rejected: proposals.filter(p => p.status === "rejected").length,
      };
      return {
        sources: sources.length,
        proposals: proposals.length,
        canonical: allKnowledge().length,
        pending_reviews: proposalsByStatus.proposed,
        active_canonical: knowledge.filter(k => k.status === "canonical").length,
        proposals_by_status: proposalsByStatus,
        recent_activity: copy(events),
        engine: { name: "Synthetic demo", available: false, detail: "Local examples only. No model or API is connected.", container_tag: "sample", degraded: false },
      };
    },
    sources: async () => copy(sources),
    proposals: async () => copy(proposals.filter(p => p.status === "proposed")),
    dreaming: async () => [],
    runDreaming: async () => { throw new Error("Sample data cannot queue a dreaming pass."); },
    knowledgeRecord: async key => copy(find(allKnowledge(), key)),
    knowledge: async (q = "", options?: { as_of?: string; include_superseded?: boolean; limit?: number }) => {
      let list = copy(allKnowledge().filter(k => k.statement.toLowerCase().includes(q.toLowerCase())));
      if (options?.as_of) {
        const asOfTime = new Date(options.as_of).getTime();
        list = list.filter(k => {
          const from = k.valid_from ? new Date(k.valid_from).getTime() : new Date(k.approved_at).getTime();
          const to = k.valid_to ? new Date(k.valid_to).getTime() : Infinity;
          return from <= asOfTime && to > asOfTime;
        });
      } else if (!options?.include_superseded) {
        list = list.filter(k => k.status === "canonical");
      }
      if (options?.limit !== undefined) list = list.slice(0, options.limit);
      return list;
    },
    integrity: async () => ({ stale_count: knowledge.filter(k => k.stale).length, conflict_count: 0, issues: knowledge.filter(k => k.stale).map(k => ({kind: "stale_source" as const, knowledge_id: k.id, related_id: null, detail: "Sample source has a newer version. Review its approved knowledge."})) }),
    createSource: async payload => capture(payload),
    capture: async (payload: CapturePayload) => {
      const text = (payload.text || "").trim();
      const content = payload.url ? `${text}\n\nSource: ${payload.url}` : text;
      if (content.length < 20) throw new Error("Too short to capture: add a few words.");
      const firstLine = text.split("\n").find(line => line.trim())?.trim() ?? "";
      return capture({
        title: payload.title?.trim() || (firstLine.length >= 3 ? firstLine.slice(0, 80) : payload.url || "Quick capture"),
        kind: payload.kind ?? "note",
        sensitivity: payload.sensitivity ?? "private",
        content,
      });
    },
    today: async () => {const pending=proposals.filter(p=>p.status==="proposed");const open=unanswered.filter(u=>u.status==="open");const items=[];if(pending.length)items.push({key:"reviews",count:pending.length,label:`${pending.length} ${pending.length===1?"suggestion":"suggestions"} to review`,view:"inbox",detail:""});if(open.length)items.push({key:"unanswered",count:open.length,label:`${open.length} ${open.length===1?"question":"questions"} the Brain couldn't answer`,view:"ask",detail:""});const live=notes.length;if(live)items.push({key:"notes",count:live,label:`${live} agent working ${live===1?"note":"notes"}`,view:"working-memory",detail:""});return {generated_at:date(),items,top_unanswered:open.slice(0,5).map(u=>({id:u.id,question:u.question,times_asked:u.times_asked}))};},
    unanswered: async (status = "open") => copy(unanswered.filter(u => status === "all" || u.status === status).sort((a,b)=>b.times_asked-a.times_asked)),
    dismissUnanswered: async key => {const u=find(unanswered,key);u.status="dismissed";u.resolved_at=date();return copy(u);},
    scratchpad: async (topic = "") => copy(notes.filter(n => !topic || n.topic === topic)),
    deleteNote: async key => { notes.splice(notes.indexOf(find(notes, key)), 1); },
    promoteNote: async (key, title = "") => {
      const n = find(notes, key);
      if (n.promoted_source_id) throw new Error("This note was already promoted");
      const s = capture({ title: title || `Agent note: ${n.topic || n.content.slice(0, 60)}`, kind: "note", sensitivity: n.sensitivity, content: n.content });
      n.promoted_source_id = s.id;
      n.promoted_at = date();
      return s;
    },
    searchSources: async (query, limit = 10) => {
      const terms = query.toLowerCase().split(/\W+/).filter(t => t.length > 2);
      if (!terms.length) return [];
      const hits: SourceHit[] = [];
      sources.forEach(s => s.content.split(/(?<=[.!?])\s+/).forEach(sentence => {
        const score = terms.filter(t => sentence.toLowerCase().includes(t)).length / terms.length;
        if (score > 0) {
          const k = knowledge.find(item => item.status === "canonical" && item.source_excerpt === sentence);
          hits.push({ source_id: s.id, source_title: s.title, source_kind: s.kind, version: s.current_version, excerpt: sentence, speaker: null, status: k ? "approved" : "unreviewed", knowledge_id: k?.id ?? null, score });
        }
      }));
      return hits.sort((a, b) => b.score - a.score).slice(0, limit);
    },

    connectorIngest: async () => capture({ title: "Fetched provider document", kind: "research", sensitivity: "internal", content: "A document fetched from a connected provider, staged for human review before any of it becomes canonical knowledge." }),
    sourceVersions: async key => copy(versions.get(key) ?? []),
    addSourceVersion: async (key, content, changeNote) => { const s = find(sources,key); const v: SourceVersion = {id: id("version"),source_id:key,version:++s.current_version,content_hash:id("hash"),content,parser_version:"sample",change_note:changeNote,created_at:date(),span_count:1,proposal_count:1}; const p: Proposal = {id:id("proposal"),source_id:key,source_title:s.title,type:"lesson",statement:content.split(/[.!?]/)[0],rationale:"Sample interpretation of the updated source.",source_excerpt:content,status:"proposed",critic_notes:"Demo extraction only; review the source before approving.",created_at:date()}; proposals.unshift(p);proposalVersions.set(p.id,v.id);s.proposal_count++; s.content=content;s.content_hash=v.content_hash;versions.get(key)?.unshift(v);knowledge.filter(k=>k.source_id===key).forEach(k=>k.stale=true);event("source.versioned",s.title);return copy(v); },
    deletionPreview: async key => {
      const s = find(sources, key);
      const canon = knowledge.filter(k => k.source_id === key).length;
      const props = proposals.filter(p => p.source_id === key).length;
      const vers = (versions.get(key) ?? []).length;
      return {
        source_id: key,
        source_title: s.title,
        canonical_items: canon,
        knowledge_revisions: canon,
        proposals: props,
        source_versions: vers,
        blocked: canon > 0,
        reason: canon > 0 ? "Source backs canonical knowledge or revision history; supersede or export before deletion." : "No canonical knowledge depends on this source.",
      };
    },
    deleteSource: async key => {
      const s = find(sources, key);
      const canon = knowledge.filter(k => k.source_id === key).length;
      if (canon > 0) throw new Error("Source backs canonical knowledge; deletion blocked.");
      const idx = sources.findIndex(item => item.id === key);
      if (idx >= 0) sources.splice(idx, 1);
      return {
        source_id: key,
        deleted: true,
        versions_deleted: (versions.get(key) ?? []).length,
        spans_deleted: 1,
        proposals_deleted: proposals.filter(p => p.source_id === key).length,
        detail: `Deleted source '${s.title}'.`,
      };
    },
    knowledgeRevisions: async key => copy(revisions.get(key) ?? []),
    knowledgeEdges: async () => [],
    supersedeKnowledge: async (key, statement, rationale, note) => {const k=find(knowledge,key);k.last_reviewed_at=date();k.statement=statement;k.rationale=rationale;k.version++;k.revision_count++;k.approved_at=date();const original=revisions.get(key)![0];revisions.get(key)!.unshift({...original,id:id("revision"),revision:k.version,statement,rationale,change_note:note,approved_at:k.approved_at});event("knowledge.revised",statement);return copy(k);},
    approveProposal: async (key, statement, rationale, _tags, asNew, chosen, dates) => {
      const p = find(proposals, key);
      const chosenRefs = chosen ?? (typeof _tags === "object" && !Array.isArray(_tags) && _tags !== null && "entities" in _tags ? (_tags as { entities?: EntityRef[] }).entities : undefined);
      const chips = chipsFor(chosenRefs ?? p.entities ?? []);
      if (p.status !== "proposed") throw new Error("Sample proposal has already been reviewed.");
      const isAsNew = typeof asNew === "boolean" ? asNew : (typeof _tags === "object" && !Array.isArray(_tags) && _tags !== null && "as_new" in _tags ? (_tags as { as_new?: boolean }).as_new : false);
      const target = !isAsNew && p.relation && p.relation !== "new" ? knowledge.find(item => item.id === p.target_knowledge_id) : undefined;
      const timeframeData = dates ?? (typeof _tags === "object" && !Array.isArray(_tags) && _tags !== null ? (_tags as Timeframe) : undefined);
      if (target) {
        p.status = "approved";
        target.statement = statement;
        target.rationale = rationale;
        target.source_id = p.source_id;
        target.source_title = p.source_title;
        target.source_excerpt = p.source_excerpt;
        target.version += 1;
        target.revision_count += 1;
        target.entities = [...(target.entities ?? []), ...chips.filter(chip => !(target.entities ?? []).some(old => old.id === chip.id))];
        Object.assign(target, dated(timeframeData));
        revisions.get(target.id)?.unshift({
          id: id("revision"),
          knowledge_id: target.id,
          revision: target.version,
          statement,
          rationale,
          source_id: p.source_id,
          source_version_id: proposalVersions.get(p.id) ?? `${p.source_id}-v1`,
          source_span_id: null,
          source_excerpt: p.source_excerpt,
          change_note: "Sample update from new evidence",
          approved_at: date(),
        });
        event("knowledge.updated", statement);
        return copy(target);
      }
      p.status = "approved";
      const k: Knowledge = {
        id: id("knowledge"),
        proposal_id: p.id,
        source_id: p.source_id,
        source_title: p.source_title,
        type: p.type,
        statement,
        rationale,
        source_excerpt: p.source_excerpt,
        status: "canonical",
        version: 1,
        approved_at: date(),
        revision_count: 1,
        stale: false,
        conflict_ids: [],
        entities: chips,
        ...dated(timeframeData),
      };
      knowledge.unshift(k);
      revisions.set(k.id, [
        {
          id: id("revision"),
          knowledge_id: k.id,
          revision: 1,
          statement,
          rationale,
          source_id: k.source_id,
          source_version_id: proposalVersions.get(p.id) ?? `${k.source_id}-v1`,
          source_span_id: null,
          source_excerpt: k.source_excerpt,
          change_note: "Sample approval",
          approved_at: k.approved_at,
        },
      ]);
      event("knowledge.approved", statement);
      return copy(k);
    },
    batchApproveProposals: async (keys: string[]) => {
      const approvedIds: string[] = [];
      for (const key of keys) {
        const p = proposals.find(item => item.id === key);
        if (p && p.status === "proposed") {
          p.status = "approved";
          const k: Knowledge = {
            id: id("knowledge"),
            proposal_id: p.id,
            source_id: p.source_id,
            source_title: p.source_title,
            type: p.type,
            statement: p.statement,
            rationale: p.rationale,
            source_excerpt: p.source_excerpt,
            status: "canonical",
            version: 1,
            approved_at: date(),
            revision_count: 1,
            stale: false,
            conflict_ids: [],
            entities: chipsFor(p.entities ?? []),
            ...dated(),
          };
          knowledge.unshift(k);
          approvedIds.push(k.id);
          event("knowledge.approved", p.statement);
        }
      }
      return { approved: approvedIds.length, failed: keys.length - approvedIds.length, knowledge_ids: approvedIds, errors: [] };
    },
    rejectProposal: async (key, reason) => {
      const p = find(proposals, key);
      p.status = "rejected";
      event("proposal.rejected", reason);
      return copy(p);
    },
    batchRejectProposals: async (keys: string[], reason?: string) => {
      let count = 0;
      for (const key of keys) {
        const p = proposals.find(item => item.id === key);
        if (p && p.status === "proposed") {
          p.status = "rejected";
          count++;
          event("proposal.rejected", reason ?? "Batch rejected");
        }
      }
      return { rejected: count, failed: keys.length - count, errors: [] };
    },
    entities: async (kind, query = "") =>
      entities
        .filter(e => (!kind || e.kind === kind) && (!query || `${e.name} ${e.aliases.join(" ")}`.toLowerCase().includes(query.toLowerCase())))
        .map(entityView)
        .filter(e => e.item_count > 0)
        .sort((a, b) => b.item_count - a.item_count || a.name.localeCompare(b.name)),
    profile: async (limit = 25) => {
      const active = knowledge.filter((item) => item.status === "canonical" && !item.superseded_by && !item.expired);
      const toEntry = (item: Knowledge) => ({
        text: item.statement,
        knowledge_id: item.id,
        source_id: item.source_id,
        source_title: item.source_title,
        type: item.type,
        sensitivity: sources.find((s) => s.id === item.source_id)?.sensitivity ?? "internal",
        approved_at: item.approved_at,
        expires_at: item.expires_at ?? null,
      });
      const dynamicEntries = active
        .filter((item) => Boolean(item.expires_at || item.review_by) || /\b(currently|working on|this week|this month|this quarter|deadline)\b/i.test(item.statement))
        .slice(0, limit)
        .map(toEntry);
      const dynamicIds = new Set(dynamicEntries.map((entry) => entry.knowledge_id));
      const staticEntries = active
        .filter((item) => !dynamicIds.has(item.id))
        .slice(0, limit)
        .map(toEntry);
      return {
        workspace_id: "sample-workspace",
        owner_key: "workspace",
        user_id: null,
        static: staticEntries,
        dynamic: dynamicEntries,
        total_items: staticEntries.length + dynamicEntries.length,
        version: 1,
        generator: "deterministic",
        built_at: date(),
      };
    },
    rebuildProfile: async (limit = 25) => {
      const active = knowledge.filter((item) => item.status === "canonical" && !item.superseded_by && !item.expired);
      const toEntry = (item: Knowledge) => ({
        text: item.statement,
        knowledge_id: item.id,
        source_id: item.source_id,
        source_title: item.source_title,
        type: item.type,
        sensitivity: sources.find((s) => s.id === item.source_id)?.sensitivity ?? "internal",
        approved_at: item.approved_at,
        expires_at: item.expires_at ?? null,
      });
      const dynamicEntries = active
        .filter((item) => Boolean(item.expires_at || item.review_by) || /\b(currently|working on|this week|this month|this quarter|deadline)\b/i.test(item.statement))
        .slice(0, limit)
        .map(toEntry);
      const dynamicIds = new Set(dynamicEntries.map((entry) => entry.knowledge_id));
      const staticEntries = active
        .filter((item) => !dynamicIds.has(item.id))
        .slice(0, limit)
        .map(toEntry);
      return {
        workspace_id: "sample-workspace",
        owner_key: "workspace",
        user_id: null,
        static: staticEntries,
        dynamic: dynamicEntries,
        total_items: staticEntries.length + dynamicEntries.length,
        version: 2,
        generator: "deterministic",
        built_at: date(),
      };
    },
    entity: async key => {
      const e = find(entities, key);
      const items = linkedTo(e.id);
      const counts = new Map<string, number>();
      items.forEach(k => (k.entities ?? []).forEach(chip => {
        if (chip.id && chip.id !== e.id) counts.set(chip.id, (counts.get(chip.id) ?? 0) + 1);
      }));
      return {
        ...entityView(e),
        items: copy(items),
        related: [...counts.entries()].map(([other, count]) => ({ ...entityView(find(entities, other)), item_count: count })),
      };
    },
    createEntity: async payload => {
      if (entityByName(payload.name)) throw new Error(`${payload.name} is already a name or alias in this workspace`);
      const e: Entity = { id: id("entity"), name: payload.name, kind: payload.kind, aliases: payload.aliases ?? [], item_count: 0 };
      entities.push(e);
      if (payload.link_existing !== false) knowledge.filter(k => k.statement.toLowerCase().includes(e.name.toLowerCase())).forEach(k => {
        k.entities = [...(k.entities ?? []), { id: e.id, name: e.name, kind: e.kind }];
      });
      event("entity.created", e.name);
      return entityView(e);
    },
    updateEntity: async (key, payload) => {
      const e = find(entities, key);
      if (payload.name && payload.name !== e.name) {
        e.aliases = [...e.aliases, e.name];
        e.name = payload.name;
      }
      if (payload.kind) e.kind = payload.kind;
      if (payload.aliases) e.aliases = payload.aliases;
      knowledge.forEach(k => {
        k.entities = (k.entities ?? []).map(chip => chip.id === e.id ? { id: e.id, name: e.name, kind: e.kind } : chip);
      });
      event("entity.updated", e.name);
      return entityView(e);
    },
    mergeEntity: async (key, intoId) => {
      const dup = find(entities, key);
      const keep = find(entities, intoId);
      if (dup.id === keep.id) throw new Error("An entity cannot be merged into itself");
      knowledge.forEach(k => {
        const chips = k.entities ?? [];
        if (chips.some(chip => chip.id === dup.id)) {
          k.entities = [...chips.filter(chip => chip.id !== dup.id && chip.id !== keep.id), { id: keep.id, name: keep.name, kind: keep.kind }];
        }
      });
      keep.aliases = [...keep.aliases, dup.name, ...dup.aliases];
      entities.splice(entities.indexOf(dup), 1);
      event("entity.merged", `${dup.name} into ${keep.name}`);
      return entityView(keep);
    },
    reviewProposals: async (keys, action, reason) => {
      const result: BatchReviewResult = { approved: [], rejected: [], skipped: [] };
      for (const key of keys) {
        const p = proposals.find(item => item.id === key);
        if (!p || p.status !== "proposed") {
          result.skipped.push({ proposal_id: key, reason: p ? "Sample proposal has already been reviewed." : "Not found" });
          continue;
        }
        if (action === "approve") {
          const k = await client.approveProposal(p.id, p.statement, p.rationale);
          result.approved.push(k.id);
        } else {
          p.status = "rejected";
          event("proposal.rejected", reason ?? "Sample batch reject");
          result.rejected.push(p.id);
        }
      }
      return result;
    },
    dismissSourceProposals: async (sourceKey, reason) => {
      const pending = proposals.filter(p => p.source_id === sourceKey && p.status === "proposed");
      pending.forEach(p => { p.status = "rejected"; });
      if (pending.length) event("proposal.rejected", reason);
      return { source_id: sourceKey, rejected: pending.length };
    },
    setTimeframe: async (key, changes) => {
      const k = find(knowledge, key);
      Object.assign(k, changes, flags({ ...k, ...changes } as Knowledge));
      event("knowledge.timeframe", k.statement);
      return copy(k);
    },
    markReviewed: async (key, days = 90) => {
      const k = find(knowledge, key);
      k.last_reviewed_at = date();
      k.review_by = days ? new Date(Date.now() + days * 86_400_000).toISOString() : null;
      Object.assign(k, flags(k));
      event("knowledge.reviewed", k.statement);
      return copy(k);
    },
    checkup: async (limit = 300) => {
      const live = knowledge.filter(k => k.status === "canonical");
      const open = live.filter(k => !k.last_reviewed_at);
      const items = open.slice(0, limit).map(k => ({ knowledge: copy(k), problems: k.statement.split(/\s+/).length < 6 ? ["short" as const] : [], suggestion: null }));
      return { remaining: open.length, kept: live.length - open.length, retired: knowledge.filter(k => k.status === "retired").length, items };
    },
    retiredKnowledge: async () => copy(knowledge.filter(k => k.status === "retired")),
    retireKnowledge: async key => { const k = find(knowledge, key); k.status = "retired"; event("knowledge.retired", k.statement); return copy(k); },
    restoreKnowledge: async key => { const k = find(knowledge, key); k.status = "canonical"; event("knowledge.restored", k.statement); return copy(k); },
    gardening: async () => {
      const live = knowledge.filter(k => k.status === "canonical");
      const item = (k: Knowledge, detail: string) => ({ knowledge_id: k.id, statement: k.statement, detail });
      const report = {
        generated_at: date(),
        due_for_review: live.filter(k => flags(k).due_for_review).map(k => item(k, `Review was due ${k.review_by?.slice(0, 10)}`)),
        expired: live.filter(k => flags(k).expired).map(k => item(k, `Expired ${k.expires_at?.slice(0, 10)}`)),
        source_changed: live.filter(k => k.stale).map(k => item(k, "The sentence it rests on changed in a newer version")),
        conflicts: [],
        duplicates: [],
        unused: [],
      } as unknown as Gardening;
      const keys = ["due_for_review", "expired", "source_changed", "conflicts", "duplicates", "unused"] as const;
      report.counts = Object.fromEntries(keys.map(key => [key, report[key].length])) as Gardening["counts"];
      report.total = keys.reduce((sum, key) => sum + report[key].length, 0);
      return report;
    },
    sendGardening: async () => ({ sent: false, reason: "The demo workspace has no Hermes connection.", text: "" }),
    evalQuestions: async () => copy(evalQuestions),
    addEvalQuestion: async payload => {const expected=payload.expected_ids ?? [];if(!payload.expect_abstain&&!expected.length)throw new Error("Name at least one expected item, or mark it as abstain");const q:EvalQuestion={id:id("evq"),question:payload.question,expected_ids:expected,expect_abstain:!!payload.expect_abstain,note:payload.note ?? "",created_at:date()};evalQuestions.push(q);return copy(q);},
    deleteEvalQuestion: async key => {evalQuestions.splice(evalQuestions.indexOf(find(evalQuestions,key)),1);},
    runEval: async (label = "") => {const results=await Promise.all(evalQuestions.map(async q=>{const r=await client.chat(q.question);const cited=r.citations.map(c=>c.knowledge_id);const passed=q.expect_abstain?!r.grounded:r.grounded&&cited.some(c=>q.expected_ids.includes(c));return {id:q.id,question:q.question,expect_abstain:q.expect_abstain,expected_ids:q.expected_ids,passed,grounded:r.grounded,cited_ids:cited,retrieved_ids:cited,hit_rank:passed&&!q.expect_abstain?1:null,stale_ids:[],reason:passed?"":q.expect_abstain?"Answered a question it should abstain on":"Answered without citing an expected item"};}));const answerable=results.filter(r=>!r.expect_abstain);const abstain=results.filter(r=>r.expect_abstain);const share=(a:number,b:number)=>b?Math.round(a/b*1000)/1000:null;const run:EvalReport={id:id("evr"),label,created_at:date(),results,summary:{questions:results.length,passed:results.filter(r=>r.passed).length,pass_rate:share(results.filter(r=>r.passed).length,results.length),answerable:answerable.length,recall_at_8:share(answerable.filter(r=>r.hit_rank).length,answerable.length),mrr:share(answerable.filter(r=>r.hit_rank).length,answerable.length),answered_correctly:answerable.filter(r=>r.passed).length,abstain_questions:abstain.length,abstained_correctly:abstain.filter(r=>r.passed).length,false_answers:abstain.filter(r=>!r.passed).length,stale_questions:0,write_answers:false}};evalRuns.unshift({id:run.id,label,summary:run.summary,created_at:run.created_at});return copy(run);},
    evalRuns: async () => copy(evalRuns),
    chat: async question => {const terms=question.toLowerCase().split(/\W+/).filter(x=>x.length>3);const atoms=knowledge.filter(k=>terms.some(t=>k.statement.toLowerCase().includes(t)));const key=questionKey(question);const logged=unanswered.find(u=>u.id===`unq-${key}`);if(!atoms.length){if(logged){logged.times_asked++;logged.question=question;logged.status="open";logged.last_asked_at=date();}else unanswered.push({id:`unq-${key}`,question,times_asked:1,via:"console",near_ids:[],status:"open",first_asked_at:date(),last_asked_at:date(),resolved_at:null});}else if(logged&&logged.status==="open"){logged.status="answered";logged.resolved_at=date();}return {answer:atoms.length?`Sample cited retrieval:\n\n${atoms.map(k=>k.statement).join("\n\n")}`:"No matching approved sample knowledge. Try asking about onboarding, customer owners, or decisions.",grounded:atoms.length>0,citations:atoms.map(k=>({knowledge_id:k.id,source_id:k.source_id,source_title:k.source_title,excerpt:k.source_excerpt}))};},
    exportUrl: "", // Workspace export is intentionally absent from the demo shell.
    getWorkspacePolicy: async () => ({
      capture_approval_mode: "always_review",
      auto_approve_enabled: false,
      auto_approve_types: "fact,preference",
      auto_approve_max_sensitivity: "internal",
      require_clean_critic: true,
      require_zero_conflicts: true,
    }),
    updateWorkspacePolicy: async (_slug?: string, policy?: Partial<WorkspacePolicy>) => ({
      capture_approval_mode: policy?.capture_approval_mode ?? "always_review",
      auto_approve_enabled: policy?.auto_approve_enabled ?? false,
      auto_approve_types: policy?.auto_approve_types ?? "fact,preference",
      auto_approve_max_sensitivity: policy?.auto_approve_max_sensitivity ?? "internal",
      require_clean_critic: policy?.require_clean_critic ?? true,
      require_zero_conflicts: policy?.require_zero_conflicts ?? true,
    }),
    reindexKnowledge: async () => ({
      status: "ok",
      total_records: knowledge.length,
      embedded: knowledge.length,
      fts_synced: knowledge.length,
    }),
    previewChatImport: async () => {
      throw new Error("Chat import is available in the live workspace only.");
    },
    importChats: async () => {
      throw new Error("Chat import is available in the live workspace only.");
    },
    exportWorkspace: async () => ({
      blob: new Blob([JSON.stringify({ schema_version: 4, demo: true })], { type: "application/json" }),
      filename: `brain-demo-export-${new Date().toISOString().slice(0, 10)}.json`,
    }),
    previewRestore: async () => ({
      schema_version: 4,
      valid: true,
      empty_workspace: false,
      counts: { sources: sources.length, canonical_items: knowledge.length },
    }),
    restoreWorkspace: async () => {
      throw new Error("Restore is not available in the sample workspace.");
    },
    previewTransfer: async () => {
      throw new Error("Workspace transfer is not available in the sample workspace.");
    },
    transfer: async () => {
      throw new Error("Workspace transfer is not available in the sample workspace.");
    },
    interviews: async()=>copy(interviews), interview: async key=>copy(find(interviews,key)),
    mcpConnections: async()=>copy(connections),
    workspaces: async()=>[{ id:"demo", slug:"default", name:"Demo workspace", created_at:"2026-01-01T00:00:00Z" }],
    agentTokens: async()=>[],
    createAgentToken: async()=>{ throw new Error("Agent keys are unavailable in the demo."); },
    setAgentTrusted: async()=>{ throw new Error("Agent keys are unavailable in the demo."); },
    revokeAgentToken: async()=>undefined,
    restrictAgentTokenReadAccess: async()=>undefined,
    agentActivity: async()=>[],
    createInterview: async payload=>{const s:InterviewSessionDetail={...payload,id:id("interview"),workspace_id:"sample-workspace",topic:payload.topic??"",person:payload.person??"",audience:payload.audience??"",outcome:payload.outcome??"",status:"active",source_id:null,created_at:date(),completed_at:null,question_count:0,response_count:0,extracted_count:0,questions:[]};interviews.unshift(s);return copy(s);},
    addQuestion: async(key,text)=>{const s=find(interviews,key);const q={id:id("question"),session_id:key,ordinal:++s.question_count,question_text:text,response_text:"",extracted:false,created_at:date()};s.questions.push(q);return copy(q);},
    submitResponse: async(key,qid,text)=>{const s=find(interviews,key);const q=find(s.questions,qid);if(!q.response_text)s.response_count++;q.response_text=text;if(!q.extracted)s.extracted_count++;q.extracted=true;capture({title:`${s.title} — response`,kind:"interview",sensitivity:"private",content:text});return copy(q);},
    completeInterview: async key=>{const s=find(interviews,key);s.status="completed";s.completed_at=date();return copy(s);},
    drafts: async()=>copy(drafts),draft:async key=>copy(find(drafts,key)),createDraft:async payload=>copy(makeDraft(payload)),
    addSection:async(key,payload)=>copy(section(find(drafts,key),payload)),deleteSection:async(key,sid)=>{const d=find(drafts,key);d.sections=d.sections.filter(s=>s.id!==sid);d.section_count=d.sections.length;d.citation_count=d.sections.reduce((n,s)=>n+s.citations.length,0);},
    assembleDraft:async payload=>{const d=makeDraft(payload);payload.knowledge_ids.forEach(key=>{const k=find(knowledge,key);section(d,{title:k.type,content:k.statement+(payload.include_excerpts?`\n\nEvidence: ${k.source_excerpt}`:""),knowledge_ids:[key]});});event("draft.assembled",d.title);return copy(d);},
  };
  return client;
}
