import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ArrowUpRight, ListChecks } from "lucide-react";
import { Conflict, type Job, type JobResume, type JobSensitivity, type JobStatus } from "./api";
import { useBrainClient } from "./client";
import { JobTimeline } from "./JobTimeline";

const sensitivities: JobSensitivity[] = ["public", "internal", "private"];
const statuses: JobStatus[] = ["active", "paused", "completed", "canceled"];

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "Couldn’t reach the workspace.";
}

export function SharedJobs() {
  const client = useBrainClient();
  const [jobs, setJobs] = useState<Job[]>();
  const [selected, setSelected] = useState<string>();
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const [creating, setCreating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [createError, setCreateError] = useState("");

  useEffect(() => {
    let active = true;
    client.listJobs().then(result => {
      if (!active) return;
      if (!Array.isArray(result)) throw new Error("Job list unavailable.");
      setJobs(result);
      setLoadError("");
    }).catch(error => {
      if (active) setLoadError(errorMessage(error));
    });
    return () => { active = false; };
  }, [client, reload]);

  const update = useCallback((job: Job) => {
    setJobs(previous => {
      if (previous?.some(row => row.id === job.id && row.version > job.version)) return previous;
      return [job, ...(previous ?? []).filter(row => row.id !== job.id)]
        .sort((left, right) => right.updated_at.localeCompare(left.updated_at));
    });
  }, []);

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const title = String(fields.get("title")).trim();
    const goal = String(fields.get("goal")).trim();
    const label = String(fields.get("client")).trim();
    if (!title || !goal || !label) { setCreateError("Enter a title, goal and client."); return; }
    setSaving(true);
    setCreateError("");
    try {
      const job = await client.createJob({ title, goal, sensitivity: fields.get("sensitivity") as JobSensitivity, client: label });
      update(job);
      setSelected(job.id);
      setCreating(false);
    } catch (error) {
      setCreateError(errorMessage(error));
    } finally {
      setSaving(false);
    }
  }

  return <section className="operations jobs" aria-labelledby="shared-jobs-title">
    <div className="run-header">
      <h2 id="shared-jobs-title"><ListChecks size={17} aria-hidden="true" /> Shared-Context Jobs &amp; Handoff</h2>
      <button className="secondary-button" type="button" aria-expanded={creating}
        disabled={saving || (!jobs && !loadError)} onClick={() => { setCreating(!creating); setCreateError(""); }}>{creating ? "Cancel new job" : "New job"}</button>
    </div>
    <p className="section-sub">Pick up work from any client without restating the brief.</p>
    {creating && <form className="job-card job-form" aria-label="New job" onSubmit={create}>
      <label className="run-field">Title<input name="title" required maxLength={240} disabled={saving} /></label>
      <label className="run-field">Goal<textarea name="goal" required maxLength={4000} rows={3} disabled={saving} /></label>
      <div className="job-form-pair">
        <label className="run-field">Sensitivity<select name="sensitivity" defaultValue="internal" disabled={saving}>
          {sensitivities.map(value => <option key={value}>{value}</option>)}
        </select></label>
        <label className="run-field">Client<input name="client" defaultValue="web" required maxLength={80} disabled={saving} /></label>
      </div>
      {createError && <p role="alert">{createError}</p>}
      <button className="primary-button" disabled={saving}>{saving ? "Creating…" : "Create job"}</button>
    </form>}
    <div className="job-layout">
      <div className="job-list">
        <h3>Active &amp; recent jobs</h3>
        {loadError && <p role="alert">{loadError} <button className="link-button" onClick={() => setReload(value => value + 1)}>Retry jobs</button></p>}
        {!jobs && !loadError && <p role="status">Loading jobs…</p>}
        {jobs?.length === 0 && <p className="section-sub">No jobs yet. Create a job to start a handoff.</p>}
        {jobs?.map(job => <button key={job.id} type="button" className="job-row" aria-pressed={selected === job.id} onClick={() => setSelected(job.id)}>
          <strong>{job.title}</strong>
          <span className="job-meta">
            <span className="run-state job-status" data-status={job.status}>{job.status}</span>{" "}
            <span className="run-state">{job.sensitivity}</span>{" "}
            <span>v{job.version}</span>{" "}<span>Last client: {job.last_client}</span>
          </span>
        </button>)}
      </div>
      {selected
        ? <JobHandoff key={selected} id={selected} onUpdate={update} />
        : <p className="job-card section-sub">Select a job to resume its context and add a checkpoint.</p>}
    </div>
  </section>;
}

function JobLines({ items }: { items: string[] }) {
  return items.length ? <ul>{items.map((item, index) => <li key={index}>{item}</li>)}</ul> : <p className="section-sub">None recorded.</p>;
}

function JobHandoff({ id, onUpdate }: { id: string; onUpdate: (job: Job) => void }) {
  const client = useBrainClient();
  const [pack, setPack] = useState<JobResume>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);
  const [conflict, setConflict] = useState("");
  const [summary, setSummary] = useState("");
  const [steps, setSteps] = useState("");
  const [status, setStatus] = useState<JobStatus>();
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const [copyNotice, setCopyNotice] = useState("");
  const [showTimeline, setShowTimeline] = useState(false);

  useEffect(() => {
    let active = true;
    client.resumeJob(id, { client: "web" }).then(result => {
      if (!active) return;
      setPack(result);
      setLoading(false);
      setConflict("");
    }, error => {
      if (!active) return;
      setPack(undefined);
      setError(errorMessage(error));
      setLoading(false);
    });
    return () => { active = false; };
  }, [client, id, reload]);

  useEffect(() => {
    if (pack) onUpdate(pack.job);
  }, [pack, onUpdate]);

  function refresh() {
    setError("");
    setLoading(true);
    setCopyNotice("");
    setReload(value => value + 1);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!pack || loading || conflict || saving) return;
    const next_steps = steps.split(/\r?\n/).map(step => step.trim()).filter(Boolean);
    setError("");
    setNotice("");
    if (!summary.trim()) { setError("Enter a checkpoint summary."); return; }
    if (next_steps.length > 12 || next_steps.some(step => step.length > 2000)) {
      setError("Enter up to 12 next steps, with no more than 2,000 characters per line.");
      return;
    }
    setSaving(true);
    try {
      const previous = pack.latest_checkpoint;
      const result = await client.checkpointJob(id, {
        expected_version: pack.job.version, summary: summary.trim(), next_steps, status: status ?? pack.job.status, client: "web",
        decisions: previous?.decisions ?? [], open_questions: previous?.open_questions ?? [],
        unreviewed_drafts: pack.unreviewed_drafts, metadata: previous?.metadata ?? {},
      });
      onUpdate(result.job);
      setNotice(`Checkpoint v${result.job.version} saved.`);
      setSummary("");
      setSteps("");
      setStatus(undefined);
      refresh();
    } catch (error) {
      if (error instanceof Conflict) {
        const version = (error.detail as { current_version?: unknown } | null)?.current_version;
        setConflict(`409 Conflict: another client updated this job${typeof version === "number" ? ` to v${version}` : ""}. Reload the context, then review it before saving. Your draft has been kept.`);
      } else {
        setError(errorMessage(error));
      }
    } finally {
      setSaving(false);
    }
  }

  async function copyBrief(brief: string) {
    try {
      await navigator.clipboard.writeText(brief);
      setCopyNotice("Brief copied.");
    } catch {
      setCopyNotice("Copy unavailable. Select the brief and copy it manually.");
    }
  }

  const route = window.location.hash.startsWith("#/demo/") ? "demo" : "console";
  const checkpoint = pack?.latest_checkpoint;
  return <div className="job-card job-handoff">
    {loading && <p role="status">Loading job context…</p>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error} {!pack && <button className="link-button" onClick={refresh}>Retry context</button>}</p>}
    {pack && <>
      <div className="run-header">
        <h3>{pack.job.title}</h3>
        <button className="link-button" disabled={loading || saving} onClick={refresh}>Reload context</button>
      </div>
      <section><h4>Goal</h4><p className="job-text">{pack.job.goal}</p></section>
      <div>
        <button type="button" className="secondary-button" aria-expanded={showTimeline} onClick={() => setShowTimeline(value => !value)}>
          {showTimeline ? "Hide Job Timeline" : "Show Job Timeline"}
        </button>
      </div>
      {showTimeline && <JobTimeline key={reload} id={id} route={route} version={pack.job.version} />}
      <section>
        <h4>Latest checkpoint{checkpoint && ` · v${checkpoint.version} · ${checkpoint.client}`} {checkpoint && <span className="run-state">Unreviewed</span>}</h4>
        {checkpoint ? <>
          <p className="job-text">{checkpoint.summary}</p>
          <h5>Next steps</h5><JobLines items={checkpoint.next_steps} />
          <h5>Decisions</h5><JobLines items={checkpoint.decisions} />
          <h5>Open questions</h5><JobLines items={checkpoint.open_questions} />
        </> : <p className="section-sub">No checkpoint yet.</p>}
      </section>
      <section>
        <h4>Artifacts <span className="run-state">Unreviewed</span></h4>
        {pack.artifacts.length ? <ul>{pack.artifacts.map(artifact => <li key={artifact.id}>
          <strong>{artifact.title}</strong> <small>{artifact.kind} · {artifact.sensitivity}</small>
          {artifact.content && <p className="job-text">{artifact.content}</p>}
          {artifact.uri && <p className="job-text">{artifact.uri}</p>}
        </li>)}</ul> : <p className="section-sub">None available.</p>}
      </section>
      <section className="job-context job-canonical" aria-label="Cited Canonical Knowledge">
        <h4>Cited Canonical Knowledge <span className="run-state">Approved</span></h4>
        {pack.canonical_knowledge.length ? <ul>{pack.canonical_knowledge.map(item => <li key={item.knowledge_id}>
          <strong>{item.statement}</strong>
          <blockquote>{item.source_excerpt}</blockquote>
          <a href={`#/${route}/sources?record=${encodeURIComponent(item.source_id)}`}>{item.source_title || "Original source"} <ArrowUpRight size={12} aria-hidden="true" /></a>
        </li>)}</ul> : <p className="section-sub">No approved context available.</p>}
      </section>
      <section className="job-context job-drafts" aria-label="Unreviewed Drafts">
        <h4>Unreviewed Drafts</h4>
        <JobLines items={pack.unreviewed_drafts} />
      </section>
      <section>
        <div className="run-header"><h4>Handoff brief</h4>
          <button className="secondary-button" onClick={() => void copyBrief(pack.brief)}>Copy brief</button>
        </div>
        <textarea className="job-brief" aria-label="Handoff brief" readOnly rows={6} value={pack.brief} />
        {copyNotice && <p role="status">{copyNotice}</p>}
      </section>
      <form className="job-form" aria-label="New checkpoint" onSubmit={save}>
        <h4>New checkpoint</h4>
        <p className="section-sub">Based on v{pack.job.version} · Saving as web</p>
        {conflict && <p className="job-conflict" role="alert">{conflict}</p>}
        <label className="run-field">Summary<textarea required rows={3} maxLength={2000} value={summary} onChange={event => setSummary(event.target.value)} disabled={saving} /></label>
        <label className="run-field">Next steps (one per line)<textarea rows={3} value={steps} onChange={event => setSteps(event.target.value)} disabled={saving} /></label>
        <label className="run-field">Status<select value={status ?? pack.job.status} onChange={event => setStatus(event.target.value as JobStatus)} disabled={saving}>
          {statuses.map(value => <option key={value}>{value}</option>)}
        </select></label>
        <button className="primary-button" disabled={loading || saving || !!conflict}>{saving ? "Saving…" : "Save checkpoint"}</button>
      </form>
    </>}
  </div>;
}
