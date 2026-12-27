import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ArrowUpRight, Workflow } from "lucide-react";
import type { AgentDefinition, AgentRun, AgentRunCreate, AgentWork, ExternalAgentKey, Job, JobSensitivity, PersonaDetail, PersonaDivision, PersonaSummary } from "./api";
import { useBrainClient } from "./client";

const sensitivities: JobSensitivity[] = ["public", "internal", "private"];
const open = (run: AgentRun) => run.status === "pending" || run.status === "running";

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "Couldn’t reach the workspace.";
}

export function AgentRuns() {
  const client = useBrainClient();
  const [runs, setRuns] = useState<AgentRun[]>();
  const [agents, setAgents] = useState<AgentDefinition[]>();
  const [work, setWork] = useState<AgentWork[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [selected, setSelected] = useState<string>();
  const [error, setError] = useState("");
  const [agentError, setAgentError] = useState("");
  const [formError, setFormError] = useState("");
  const [dispatching, setDispatching] = useState(false);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let active = true;
    let timer = 0;
    async function refresh() {
      try {
        // The work queue needs its own scope; a session without it still sees runs.
        const [runRows, agentRows, workRows] = await Promise.all([
          client.listAgentRuns(), client.listAgentDefinitions(), client.listAgentWork().catch(() => [] as AgentWork[]),
        ]);
        if (!active) return;
        setRuns(runRows);
        setAgents(agentRows);
        setWork(Array.isArray(workRows) ? workRows : []);
        setError("");
        // Poll only while something is still moving.
        if (runRows.some(open)) timer = window.setTimeout(refresh, 3000);
      } catch (err) {
        if (active) setError(errorMessage(err));
      }
    }
    void refresh();
    return () => { active = false; window.clearTimeout(timer); };
  }, [client, reload]);

  const replace = useCallback((run: AgentRun) => {
    setRuns(previous => [run, ...(previous ?? []).filter(row => row.id !== run.id)]
      .sort((left, right) => right.created_at.localeCompare(left.created_at)));
  }, []);

  async function startDispatch() {
    setFormError("");
    if (dispatching) { setDispatching(false); return; }
    try {
      setJobs((await client.listJobs()).filter(job => job.status === "active" || job.status === "paused"));
      setDispatching(true);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function dispatch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const job_id = String(fields.get("job"));
    if (!job_id) { setFormError("Choose a job."); return; }
    const question = String(fields.get("question")).trim();
    const external = fields.getAll("external") as ExternalAgentKey[];
    const externalClient = String(fields.get("external_client") ?? "").trim();
    setBusy(true);
    setFormError("");
    try {
      const run = await client.dispatchAgentRun({
        job_id, agent: fields.get("agent") as AgentRunCreate["agent"], client: "web",
        ...(question ? { question } : {}), idempotency_key: crypto.randomUUID(),
        ...(external.length ? { external_agents: external } : {}),
        ...(external.length && externalClient ? { external_client: externalClient } : {}),
      });
      replace(run);
      setSelected(run.id);
      setDispatching(false);
      setReload(value => value + 1);
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function cancel(run: AgentRun) {
    setBusy(true);
    try {
      replace(await client.cancelAgentRun(run.id));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function change(agent: AgentDefinition, update: { enabled?: boolean; max_sensitivity?: JobSensitivity; external_allowed?: boolean }) {
    setAgentError("");
    try {
      const saved = await client.updateAgentDefinition(agent.key, update);
      setAgents(previous => previous?.map(row => row.key === saved.key ? saved : row));
    } catch (err) {
      setAgentError(errorMessage(err));
    }
  }

  const run = runs?.find(row => row.id === selected);
  return <section className="operations jobs orchestrator" aria-labelledby="agent-orchestrator-title">
    <div className="run-header">
      <h2 id="agent-orchestrator-title"><Workflow size={17} aria-hidden="true" /> Agent Orchestrator</h2>
      <button className="secondary-button" type="button" aria-expanded={dispatching} disabled={busy || !runs} onClick={() => void startDispatch()}>
        {dispatching ? "Cancel dispatch" : "Dispatch agents"}
      </button>
    </div>
    <p className="section-sub">Researcher, Summarizer and Verifier work a job from approved knowledge. Their output is an unreviewed draft.</p>
    {dispatching && <form className="job-card job-form" aria-label="Dispatch agents" onSubmit={dispatch}>
      <label className="run-field">Job<select name="job" required disabled={busy}>
        {jobs.map(job => <option key={job.id} value={job.id}>{job.title}</option>)}
      </select></label>
      {jobs.length === 0 && <p className="section-sub">No open jobs. Create a job above first.</p>}
      <label className="run-field">Question (defaults to the job goal)<textarea name="question" rows={2} maxLength={4000} disabled={busy} /></label>
      <label className="run-field">Route<select name="agent" defaultValue="auto" disabled={busy}>
        <option value="auto">Auto (router decides)</option>
        <option value="pipeline">Full pipeline</option>
        {agents?.map(agent => <option key={agent.key} value={agent.key}>{agent.name}</option>)}
      </select></label>
      <fieldset className="agent-external">
        <legend>Offer to outside workers</legend>
        <p className="section-sub">A connected tool such as Claude Code, Codex or Hermes claims the step and reports a result. The Verifier always runs built in.</p>
        {agents?.filter(agent => agent.key !== "verifier").map(agent => <label key={agent.key} className="agent-toggle">
          <input type="checkbox" name="external" value={agent.key} disabled={busy || !agent.external_allowed || !agent.enabled} /> {agent.name}
          {!agent.external_allowed && <small>kept built in</small>}
        </label>)}
        <label className="run-field">Only for this client (optional)<input name="external_client" maxLength={80} placeholder="codex" disabled={busy} /></label>
      </fieldset>
      {formError && <p role="alert">{formError}</p>}
      <button className="primary-button" disabled={busy || jobs.length === 0}>{busy ? "Dispatching…" : "Dispatch"}</button>
    </form>}
    {error && <p role="alert">{error} <button className="link-button" onClick={() => setReload(value => value + 1)}>Retry agent runs</button></p>}
    {!runs && !error && <p role="status">Loading agent runs…</p>}
    <div className="job-layout">
      <div className="job-list">
        <h3>Recent runs</h3>
        {runs?.length === 0 && <p className="section-sub">No agent runs yet. Dispatch agents on a job to start one.</p>}
        {runs?.map(row => <button key={row.id} type="button" className="job-row" aria-pressed={selected === row.id} onClick={() => setSelected(row.id)}>
          <strong>{row.question}</strong>
          <span className="job-meta">
            <RunState run={row} />
            <span>{(row.routing.plan ?? []).join(" → ") || "no agents"}</span>
            <span>from {row.client}</span>
          </span>
        </button>)}
      </div>
      {run
        ? <RunTree run={run} busy={busy} onCancel={() => void cancel(run)} />
        : <p className="job-card section-sub">Select a run to see its agents, routing decision and draft.</p>}
    </div>
    <div className="job-list" role="group" aria-label="Outside work">
      <h3>Outside work</h3>
      {work.length === 0 && <p className="section-sub">No steps are offered to outside workers right now.</p>}
      {work.map(item => <button key={item.work_id} type="button" className="job-row" onClick={() => setSelected(item.run_id)}>
        <strong>{item.agent}: {item.question}</strong>
        <span className="job-meta">
          <span className="run-state agent-run-status" data-status={item.state === "claimed" ? "running" : "pending"}>{item.state}</span>
          {item.worker ? <span>by {item.worker}</span> : <span>{item.assigned_client ? `waiting for ${item.assigned_client}` : "waiting for any worker"}</span>}
          <span>Attempt {item.attempt_count}/{item.max_attempts}</span>
          {item.progress && <span>{item.progress}</span>}
        </span>
      </button>)}
    </div>
    <div className="job-list agent-registry" role="group" aria-label="Agent registry">
      <h3>Agent registry</h3>
      {agentError && <p role="alert">{agentError}</p>}
      {agents?.map(agent => <div key={agent.key} className="job-card agent-card">
        <div className="run-header">
          <strong>{agent.name} <small>v{agent.version}</small></strong>
          <label className="agent-toggle"><input type="checkbox" checked={agent.enabled}
            onChange={event => void change(agent, { enabled: event.target.checked })} /> Enabled</label>
        </div>
        <p>{agent.description}</p>
        <span className="job-meta">
          {agent.tool_classes.map(tool => <span key={tool} className="run-state">{tool}</span>)}
          {agent.requires.length > 0 && <span>Needs: {agent.requires.join(", ")}</span>}
          <span>Up to {agent.step_budget} steps</span>
        </span>
        <p className="section-sub">Cannot: {agent.forbidden_tool_classes.join(", ")}</p>
        {agent.key === "verifier"
          ? <p className="section-sub">Always runs built in, so a draft is never checked by the tool that wrote it.</p>
          : <label className="agent-toggle"><input type="checkbox" checked={agent.external_allowed}
            onChange={event => void change(agent, { external_allowed: event.target.checked })} /> Outside workers may run this</label>}
        <label className="run-field">Highest sensitivity {agent.name} may read<select value={agent.max_sensitivity}
          onChange={event => void change(agent, { max_sensitivity: event.target.value as JobSensitivity })}>
          {sensitivities.map(value => <option key={value}>{value}</option>)}
        </select></label>
      </div>)}
    </div>
    <SpecialistPersonas />
  </section>;
}

type PersonaResult<T> = { value: T; error?: never } | { value?: never; error: string };

function SpecialistPersonas() {
  const client = useBrainClient();
  const [divisions, setDivisions] = useState<PersonaResult<PersonaDivision[]>>();
  const [personas, setPersonas] = useState<PersonaResult<PersonaSummary[]>>();
  const [query, setQuery] = useState("");
  const [division, setDivision] = useState("");
  const [selected, setSelected] = useState("");

  useEffect(() => {
    let active = true;
    void client.listPersonaDivisions().then(
      value => { if (active) setDivisions(Array.isArray(value) ? { value } : { error: "Unexpected response." }); },
      err => { if (active) setDivisions({ error: errorMessage(err) }); },
    );
    return () => { active = false; };
  }, [client]);

  useEffect(() => {
    let active = true;
    void client.listPersonas({ q: query, division, limit: 300 }).then(
      value => { if (active) setPersonas(Array.isArray(value) ? { value } : { error: "Unexpected response." }); },
      err => { if (active) setPersonas({ error: errorMessage(err) }); },
    );
    return () => { active = false; };
  }, [client, query, division]);

  function changeFilter(update: (value: string) => void, value: string) {
    update(value);
    setSelected("");
    setPersonas(undefined);
  }

  return <section className="job-list specialist-personas" aria-labelledby="specialist-personas-title">
    <h3 id="specialist-personas-title">Specialist Personas</h3>
    <p className="section-sub">Browse Agency Agents prompts to use in your own agent. Personas do not run jobs or grant permissions.</p>
    <div className="job-form-pair">
      <label className="run-field">Search personas<input type="search" value={query} onChange={event => changeFilter(setQuery, event.target.value)} /></label>
      <label className="run-field">Division<select value={division} onChange={event => changeFilter(setDivision, event.target.value)}>
        <option value="">All divisions</option>
        {divisions?.value?.map(row => <option key={row.key} value={row.key}>{row.label} ({row.count})</option>)}
      </select></label>
    </div>
    {divisions?.error && <p role="alert">Couldn’t load divisions: {divisions.error}</p>}
    <div className="job-layout">
      <div className="job-list specialist-persona-results" role="group" aria-label="Persona results">
        {!personas && <p role="status">Loading personas…</p>}
        {personas?.error && <p role="alert">Couldn’t load personas: {personas.error}</p>}
        {personas?.value?.length === 0 && <p className="section-sub">No matching personas.</p>}
        {personas?.value?.map(persona => <button key={persona.slug} type="button" className="job-row"
          aria-pressed={selected === persona.slug} onClick={() => setSelected(persona.slug)}>
          <strong>{persona.name}</strong>
          <span className="job-meta">{divisions?.value?.find(row => row.key === persona.division)?.label ?? persona.division}</span>
        </button>)}
      </div>
      {selected
        ? <PersonaPreview key={selected} slug={selected} />
        : <p className="job-card section-sub">Select a persona to view and copy its prompt.</p>}
    </div>
  </section>;
}

function PersonaPreview({ slug }: { slug: string }) {
  const client = useBrainClient();
  const [detail, setDetail] = useState<PersonaResult<PersonaDetail>>();
  const [copyState, setCopyState] = useState<"copied" | "failed">();

  useEffect(() => {
    let active = true;
    void client.getPersona(slug).then(
      value => { if (active) setDetail({ value }); },
      err => { if (active) setDetail({ error: errorMessage(err) }); },
    );
    return () => { active = false; };
  }, [client, slug]);

  useEffect(() => {
    if (copyState !== "copied") return;
    const timer = window.setTimeout(() => setCopyState(undefined), 1600);
    return () => window.clearTimeout(timer);
  }, [copyState]);

  if (!detail) return <p role="status">Loading persona prompt…</p>;
  if (detail.error !== undefined) return <p role="alert">Couldn’t load persona: {detail.error}</p>;
  const persona = detail.value;

  async function copyPrompt() {
    try {
      await navigator.clipboard.writeText(persona.rendered_prompt);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
  }

  return <div className="job-card agent-card" role="group" aria-label="Persona detail">
    <div className="run-header">
      <h4>{persona.name}</h4>
      <button className="secondary-button" type="button" onClick={() => void copyPrompt()}>Copy prompt</button>
    </div>
    <p>{persona.description}</p>
    {persona.vibe && <p className="section-sub">Vibe: {persona.vibe}</p>}
    <div className="job-meta" role="group" aria-label="Allowed tool classes">
      {persona.tool_classes.map(tool => <span key={tool} className="run-state">{tool}</span>)}
    </div>
    {copyState === "copied" && <p role="status">Prompt copied.</p>}
    {copyState === "failed" && <p role="alert">Couldn’t copy the prompt. Select the text below to copy it.</p>}
    <pre className="job-text specialist-persona-prompt" tabIndex={0} aria-label="Rendered persona prompt">{persona.rendered_prompt}</pre>
  </div>;
}

function RunState({ run }: { run: AgentRun }) {
  return <span className="run-state agent-run-status" data-status={run.status}>{run.status}</span>;
}

function overlapped(parts: AgentRun[]) {
  const spans = parts.map(part => part.attempts[part.attempts.length - 1]).filter(Boolean)
    .map(attempt => [Date.parse(attempt.started_at), attempt.finished_at ? Date.parse(attempt.finished_at) : Infinity]);
  return spans.some(([start, end], index) => spans.some(([otherStart, otherEnd], other) => other !== index && start < otherEnd && otherStart < end));
}

function seconds(attempt: AgentRun["attempts"][number]) {
  return attempt.finished_at ? ` · ${((Date.parse(attempt.finished_at) - Date.parse(attempt.started_at)) / 1000).toFixed(1)}s` : "";
}

function RunNode({ node }: { node: AgentRun }) {
  const outside = node.executor === "external";
  return <li>
    <div className="job-meta">
      <strong>{node.depth === 2 ? node.question : node.agent_key}</strong>
      <RunState run={node} />
      {node.stop_reason && node.stop_reason !== "done" && <span>{node.stop_reason}</span>}
      <span>Steps {node.steps_used}/{node.step_budget}</span>
      {outside && <span className="run-state agent-outside">Outside worker</span>}
    </div>
    {outside && open(node) && <p className="section-sub">
      {node.status === "running" && node.leased_by
        ? `Claimed by ${node.leased_by}${node.progress ? `: ${node.progress}` : ""}`
        : node.offered_at
          ? `Offered, waiting for ${node.assigned_client ?? "any worker"} to claim it.`
          : `Will be offered to ${node.assigned_client ?? "any outside worker"} when the run reaches this step.`}
    </p>}
    {node.attempts.map(attempt => <div key={attempt.number} className="agent-attempt">
      <span className="job-meta"><span>Attempt {attempt.number} · {attempt.worker_id}{seconds(attempt)}</span><span className="run-state">{attempt.status}</span></span>
      {attempt.status !== "completed" && attempt.detail && <p className="section-sub">{attempt.detail}</p>}
      {attempt.steps.length > 0 && <ul>{attempt.steps.map((step, index) => <li key={index}><code>{step.tool}</code> {step.summary}</li>)}</ul>}
    </div>)}
    {node.children.length > 0 && <>
      <p className="section-sub agent-parallel">
        {node.children.length} sub-runs{overlapped(node.children) ? ", ran in parallel" : ""}
      </p>
      <ol className="agent-tree agent-subruns" aria-label={`${node.agent_key} sub-runs`}>{node.children.map(part => <RunNode key={part.id} node={part} />)}</ol>
    </>}
  </li>;
}

function RunTree({ run, busy, onCancel }: { run: AgentRun; busy: boolean; onCancel: () => void }) {
  const route = window.location.hash.startsWith("#/demo/") ? "demo" : "console";
  const { routing, output } = run;
  const draft = output.verified_draft || output.draft;
  return <div className="job-card job-handoff" role="group" aria-label="Run detail">
    <div className="run-header">
      <h3>{run.question}</h3>
      {open(run) && <button className="secondary-button" type="button" disabled={busy} onClick={onCancel}>Cancel run</button>}
    </div>
    <span className="job-meta">
      <RunState run={run} />
      {run.stop_reason && <span>{run.stop_reason}</span>}
      <span>Steps {run.steps_used}/{run.step_budget}</span>
      <span>Spend {run.spend_used}/{run.spend_budget}</span>
      <span>Time limit {run.time_budget_seconds}s</span>
      <span>Fan-out {run.children.length}/{run.fanout_budget}</span>
      <span>Reads up to {run.max_sensitivity}</span>
      {routing.parallel && <span>Parallel: up to {routing.parallel.parallelism} at once</span>}
    </span>
    <section className="job-context" aria-label="Routing decision">
      <h4>Routing decision</h4>
      <p>{routing.reason || "No routing decision recorded."}</p>
      <p className="section-sub">Asked for: {routing.requested ?? "auto"} · Rule: {routing.rule ?? "none"}</p>
      {routing.external && <p className="section-sub">Offered to outside workers: {routing.external.agents.join(", ")}{routing.external.client ? ` (only ${routing.external.client})` : ""}</p>}
      {routing.fallbacks?.length ? <ul className="agent-fallbacks">{routing.fallbacks.map((text, index) => <li key={index}>{text}</li>)}</ul> : null}
    </section>
    <section>
      <h4>Run tree</h4>
      <ol className="agent-tree">
        {run.children.map(child => <RunNode key={child.id} node={child} />)}
      </ol>
      {run.children.length === 0 && <p className="section-sub">No agents were planned.</p>}
    </section>
    {!open(run) && <section className="job-context job-drafts" aria-label="Agent draft">
      <h4>Draft <span className="run-state">Unreviewed</span> {output.verdict && <span className="run-state">Verifier: {output.verdict}</span>}</h4>
      {draft ? <p className="job-text">{draft}</p> : <p>{output.abstained ? "The agents abstained: no approved evidence answers this." : "No draft was produced."}</p>}
      {output.claims?.some(claim => claim.status !== "verified") && <>
        <h5>Claims not verified</h5>
        <ul>{output.claims.filter(claim => claim.status !== "verified").map((claim, index) => <li key={index}>{claim.text} <span className="run-state">{claim.status}</span></li>)}</ul>
      </>}
      {output.open_questions?.length ? <><h5>Unanswered</h5><ul>{output.open_questions.map((text, index) => <li key={index}>{text}</li>)}</ul></> : null}
    </section>}
    {output.evidence?.length ? <section className="job-context job-canonical" aria-label="Agent evidence">
      <h4>Evidence <span className="run-state">Approved</span></h4>
      <ul>{output.evidence.map(item => <li key={item.knowledge_id}>
        <strong>{item.statement}</strong>
        <blockquote>{item.excerpt}</blockquote>
        <a href={`#/${route}/sources?record=${encodeURIComponent(item.source_id)}`}>{item.source_title || "Original source"} <ArrowUpRight size={12} aria-hidden="true" /></a>
      </li>)}</ul>
    </section> : null}
    {output.staged_actions?.length ? <section>
      <h4>Staged external writes</h4>
      <ul>{output.staged_actions.map(action => <li key={action.id}>{action.tool_name} <span className="run-state">{action.status}</span> — waits for a person to approve it.</li>)}</ul>
    </section> : null}
  </div>;
}
