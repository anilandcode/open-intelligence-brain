import { useEffect, useRef, useState, type FormEvent } from "react";
import { ArrowUpRight, ChevronRight, CircleCheck, ListChecks, PauseCircle } from "lucide-react";
import type { Assignment, ChannelPolicy, CreatedWebhook, OperationsData, RunBucket, RunDetail, WebhookFormat, WebhookTrigger } from "./api";
import { AgentRuns } from "./AgentRuns";
import { SharedJobs } from "./SharedJobs";
import { useBrainClient } from "./client";
import { Detail } from "./Detail";
import type { View } from "./routes";
import "./operations.css";

const buckets: Record<RunBucket, string> = {
  needs_me: "Needs me",
  in_progress: "In progress",
  blocked: "Blocked",
  verified: "Verified",
  history: "History",
};

function readable(value: string) {
  return value.replaceAll("_", " ");
}

function timestamp(value: string) {
  // SQLite returns naive UTC timestamps, PostgreSQL includes an offset.
  const utc = /Z|[+-]\d\d:\d\d$/.test(value) ? value : value + "Z";
  return new Date(utc).toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" });
}

function failure(error: unknown) {
  return error instanceof Error ? error.message : "Couldn’t reach the workspace.";
}

export function AssignGoal({ question, disabled, onAssigned }: {
  question: string; disabled: boolean; onAssigned: (id: string) => void;
}) {
  const client = useBrainClient();
  const [open, setOpen] = useState(false);
  const [due, setDue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const lastRequest = useRef<Assignment | null>(null);
  const goal = question.trim();

  async function assign() {
    setBusy(true);
    setError("");
    try {
      const due_date = due || null;
      if (lastRequest.current?.goal !== goal || lastRequest.current.due_date !== due_date) {
        lastRequest.current = { request_id: crypto.randomUUID(), goal, due_date };
      }
      const result = await client.assignGoal(lastRequest.current);
      onAssigned(result.turn_id);
    } catch (err) {
      setError(failure(err));
    } finally {
      setBusy(false);
    }
  }

  return <>
    <button type="button" className="secondary-button" disabled={disabled || goal.length < 3}
      onClick={() => { setOpen(true); setError(""); }}>Assign a goal</button>
    {open && <Detail title="Assign a research goal" onClose={() => setOpen(false)}>
      <p className="run-question">{goal}</p>
      <p>The worker will search approved public and internal knowledge. Workspace members can see this question and its result.</p>
      <label className="run-field">Due date (optional)
        <input type="date" value={due} onChange={event => setDue(event.target.value)} disabled={busy} />
      </label>
      {goal.length > 1000 && <p role="alert">Shorten the question to 1,000 characters to assign it.</p>}
      {error && <p role="alert">{error}</p>}
      <button type="button" className="primary-button" disabled={busy || goal.length > 1000} onClick={assign}>
        {busy ? "Assigning…" : "Assign research"}
      </button>
    </Detail>}
  </>;
}

type Navigate = (view: View, record?: string) => void;

export function Operations({ compact = false, record, onNavigate }: {
  compact?: boolean; record?: string; onNavigate: Navigate;
}) {
  const client = useBrainClient();
  const [bucket, setBucket] = useState<RunBucket>();
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<OperationsData | null>(null);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const limit = compact ? 3 : 30;

  useEffect(() => {
    let active = true;
    let timer: number;
    async function refresh() {
      try {
        const result = await client.operations(bucket, offset, limit);
        if (!active) return;
        if (!Array.isArray(result?.runs)) throw new Error("Agent activity unavailable.");
        setData(result);
        setError("");
        timer = window.setTimeout(refresh, 15000);
      } catch (err) {
        if (active) { setError(failure(err)); setData(null); }
      }
    }
    void refresh();
    return () => { active = false; window.clearTimeout(timer); };
  }, [client, bucket, offset, limit, reload]);

  function filter(next?: RunBucket, position = 0) {
    setOffset(position);
    setBucket(next);
  }

  const total = bucket ? data?.counts[bucket] ?? 0 : Object.values(data?.counts ?? {}).reduce((n, count) => n + count, 0);
  return <>
    {!compact && <SharedJobs />}
    {!compact && <AgentRuns />}
    <section className="operations" aria-label="Agent activity">
    <div className="run-header">
      {compact ? <h2><ListChecks size={17} /> Agent runs</h2> : <button className="link-button" onClick={() => onNavigate("proactivity")}>Channel policies</button>}
      {compact ? <button className="link-button" onClick={() => onNavigate("turns")}>View all runs <ArrowUpRight size={14}/></button>
        : <button className="secondary-button" onClick={() => onNavigate("ask")}>Assign from Ask</button>}
    </div>
    {error && <div role="alert">{error} <button className="link-button" onClick={() => setReload(r => r + 1)}>Retry</button></div>}
    {!data && !error && <p role="status">Loading agent activity…</p>}
    {data && <>
      <div className="run-filters" role="group" aria-label="Filter agent runs">
        {(Object.keys(buckets) as RunBucket[]).filter(key => !compact || key !== "history").map(key =>
          <button key={key} aria-label={buckets[key] + " " + (data.counts[key] ?? 0)}
            aria-pressed={key === bucket} onClick={() => filter(bucket === key ? undefined : key)}>
            <span>{buckets[key]}</span><strong>{data.counts[key] ?? 0}</strong>
          </button>)}
      </div>
      {data.pending_actions > 0 && <button className="run-row" onClick={() => onNavigate("connections")}>
        <strong>External actions awaiting approval</strong><span>{data.pending_actions}</span><ChevronRight size={15} />
      </button>}
      <div className="run-status">
        <span className={data.worker_online ? "run-online" : ""} />
        {data.worker_online ? "Worker online" : "No recent worker check-in"}
        {data.worker_checked_at && " · " + timestamp(data.worker_checked_at)}
      </div>
      {data.runs.length === 0 && <p className="section-sub">{bucket || offset ? "No runs in this view." : "Assign a research question from Ask to start tracking work."}</p>}
      {data.runs.map(({turn, goal, bucket: group, due_date}) =>
        <button className="run-row" key={turn.id} onClick={() => onNavigate("turns", turn.id)}>
          <span className="run-label">
            <strong>{goal ?? turn.channel + " · " + readable(turn.action)}</strong>
            <small>{timestamp(turn.updated_at)} · {readable(turn.status)}{due_date && " · Due " + due_date}</small>
          </span>
          <span className="run-state" data-group={group}>{buckets[group]}</span>
          <ChevronRight size={15} aria-hidden="true"/>
        </button>)}
      {(offset > 0 || total > offset + limit) && <div className="run-actions">
        {offset > 0 && <button className="link-button" onClick={() => filter(bucket, offset - limit)}>Previous runs</button>}
        {total > offset + limit && <button className="link-button" onClick={() => filter(bucket, offset + limit)}>Next runs</button>}
      </div>}
    </>}
    {record && <RunDrawer key={record} id={record} permissions={data} onNavigate={onNavigate}
      onChange={() => setReload(r => r + 1)} />}
    </section>
  </>;
}

function RunDrawer({ id, permissions, onNavigate, onChange }: {
  id: string; permissions: OperationsData | null; onNavigate: Navigate; onChange: () => void;
}) {
  const client = useBrainClient();
  const [run, setRun] = useState<RunDetail | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    if (pending) return;
    let active = true;
    let timer: number;
    async function load() {
      try {
        const result = await client.runDetail(id);
        if (!active) return;
        setRun(result);
        if (result.bucket === "in_progress") timer = window.setTimeout(load, 5000);
      } catch (err) {
        if (active) { setError(failure(err)); setRun(null); }
      }
    }
    void load();
    return () => { active = false; window.clearTimeout(timer); };
  }, [client, id, pending, refresh]);

  async function act(action: "verify" | "stop") {
    setError("");
    setPending(true);
    try {
      if (action === "verify") await client.verifyGoal(id);
      else await client.stopTurn(id);
      setRun(null);
      onChange();
    } catch (err) {
      setError(failure(err));
    } finally {
      setPending(false);
      setRefresh(value => value + 1);
    }
  }

  return <Detail title="Run details" onClose={() => onNavigate("turns")}>
    {error && <p role="alert">{error} <button className="link-button" onClick={() => { setError(""); setRefresh(v => v + 1); }}>Reload</button></p>}
    {!run && !error && <p role="status">Loading run…</p>}
    {run && <div className="run-detail">
      <span className="run-state" data-group={run.bucket}>{buckets[run.bucket]}</span>
      <h3>{run.goal ?? run.turn.channel + " · " + readable(run.turn.action)}</h3>
      {run.owner && <p>Owner · {run.owner}{run.due_date && " · Due " + run.due_date}</p>}
      <p>{readable(run.turn.status)} · {run.turn.steps_used} of {run.turn.step_budget} steps used</p>
      <p>{run.turn.reason}</p>
      {run.turn.plan.length > 0 && <p>Plan · {run.turn.plan.map(readable).join(" → ")}</p>}
      {run.evidence && <>
        <h4>Approved evidence · v{run.evidence.version}</h4>
        <p>{run.evidence.statement}</p>
        <blockquote>{run.evidence.source_excerpt}</blockquote>
        <button className="link-button" onClick={() => onNavigate("brain", run.evidence?.id)}>View in Brain</button>
      </>}
      {run.bucket === "verified" && run.verified_at && <p>Verified by {run.verified_by} · {timestamp(run.verified_at)}</p>}
      {run.goal && run.bucket === "blocked" && <p>Check the source and its approval, then assign the question again from Ask.</p>}
      {run.bucket === "needs_me" && run.evidence && permissions?.can_verify &&
        <button className="primary-button" disabled={pending} onClick={() => act("verify")}><CircleCheck size={16}/> Verify result</button>}
      {run.turn.steps.length > 0 && <ol className="run-timeline">
        {run.turn.steps.map(step => <li key={step.id}>
          <strong>{readable(step.tool || step.kind)}</strong> · {timestamp(step.created_at)}
          <p>{step.summary}</p>
        </li>)}
      </ol>}
      {run.turn.stop_reason && <p>Ended · {readable(run.turn.stop_reason)}</p>}
      {permissions?.can_execute && ["pending", "running", "awaiting_approval"].includes(run.turn.status) &&
        <button className="secondary-button" disabled={pending} onClick={() => act("stop")}><PauseCircle size={16}/> Stop run</button>}
    </div>}
  </Detail>;
}

const defaults: ChannelPolicy = {
  channel: "", mode: "mentions", min_confidence: 0.6, answer_threshold: 0.75,
  allow_investigate: true, react: true,
};

export function Proactivity() {
  const client = useBrainClient();
  const [rows, setRows] = useState<ChannelPolicy[]>();
  const [webhooks, setWebhooks] = useState<WebhookTrigger[]>();
  const [webhookName, setWebhookName] = useState("");
  const [webhookSuffix, setWebhookSuffix] = useState("");
  const [webhookFormat, setWebhookFormat] = useState<WebhookFormat>("brain");
  const [createdWebhook, setCreatedWebhook] = useState<CreatedWebhook | null>(null);
  const [webhookBusy, setWebhookBusy] = useState(false);
  const [webhookError, setWebhookError] = useState("");
  const [webhookNotice, setWebhookNotice] = useState("");
  const [copiedWebhookValue, setCopiedWebhookValue] = useState("");
  const [channelInput, setChannelInput] = useState("");
  const [draft, setDraft] = useState(defaults);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  useEffect(() => {
    let active = true;
    client.channelPolicies().then(values => {
      if (active) { setRows(values); setError(""); }
    }).catch(err => { if (active) setError(failure(err)); });
    return () => { active = false; };
  }, [client, reload]);
  useEffect(() => {
    let active = true;
    client.webhooks().then(values => {
      if (active) { setWebhooks(values); setWebhookError(""); }
    }).catch(err => { if (active) setWebhookError(failure(err)); });
    return () => { active = false; };
  }, [client]);

  async function createWebhook(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const suffix = webhookSuffix.trim().toLowerCase();
    if (!/^[a-z0-9-]{1,40}$/.test(suffix)) {
      setWebhookError("Use 1–40 lowercase letters, numbers, or hyphens for the channel suffix.");
      return;
    }
    setWebhookBusy(true);
    setWebhookError("");
    setWebhookNotice("");
    setCreatedWebhook(null);
    try {
      const created = await client.createWebhook({
        name: webhookName.trim(),
        channel: `webhook:${suffix}`,
        format: webhookFormat,
      });
      setCreatedWebhook(created);
      setWebhooks(await client.webhooks());
      setWebhookName("");
      setWebhookSuffix("");
      setWebhookNotice("Webhook created. Copy its secret now; it will not be shown again.");
    } catch (err) {
      setWebhookError(failure(err));
    } finally {
      setWebhookBusy(false);
    }
  }

  async function copyWebhookValue(value: string, label: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedWebhookValue(`${label} copied`);
      setWebhookNotice(`${label} copied.`);
    } catch {
      setWebhookError(`Copy failed. Select the ${label.toLowerCase()} and copy it manually.`);
    }
  }

  async function deleteWebhook(row: WebhookTrigger) {
    setWebhookBusy(true);
    setWebhookError("");
    try {
      await client.deleteWebhook(row.id);
      setWebhooks(current => (current ?? []).filter(item => item.id !== row.id));
      if (createdWebhook?.id === row.id) setCreatedWebhook(null);
      setWebhookNotice(`Deleted ${row.name}.`);
    } catch (err) {
      setWebhookError(failure(err));
    } finally {
      setWebhookBusy(false);
    }
  }

  function edit(policy: ChannelPolicy) {
    setDraft(policy);
    setNotice("");
    setError("");
  }

  function changeChannel(input: string) {
    setChannelInput(input);
    const channel = input.trim();
    if (channel === draft.channel) return;
    const saved = rows?.find(row => row.channel === channel);
    const previous = rows?.some(row => row.channel === draft.channel) ? defaults : draft;
    edit(saved ?? { ...previous, channel });
  }

  async function reloadPolicy() {
    setBusy(true);
    try {
      const latest = await client.channelPolicies();
      setRows(latest);
      edit(latest.find(row => row.channel === draft.channel) ?? draft);
    } catch (err) {
      setError(failure(err));
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const saved = await client.setChannelPolicy(draft);
      setRows(current => [saved, ...(current ?? []).filter(row => row.channel !== saved.channel)]);
      setChannelInput(saved.channel);
      setDraft(saved);
      setNotice("Saved policy for " + saved.channel);
    } catch (err) {
      setError(failure(err));
    } finally {
      setBusy(false);
    }
  }

  return <section className="operations">
    <section className="panel-card">
      <h2>Webhooks</h2>
      <p>Signed webhooks create provider events without making their payload instructions. Channel policies below decide whether the Brain acts on each event.</p>
      {!webhooks && !webhookError && <p role="status">Loading webhooks…</p>}
      {webhooks && (
        <ul className="connection-list">
          {webhooks.map(row => (
            <li className="connection-row" key={row.id}>
              <strong>{row.name}</strong>
              <span className="connection-meta">{row.channel} · {row.format} · {row.status}</span>
              <button className="text-button" type="button" disabled={webhookBusy}
                onClick={() => void deleteWebhook(row)}>Delete</button>
            </li>
          ))}
          {webhooks.length === 0 && <li className="connection-meta">No webhooks configured.</li>}
        </ul>
      )}
      <form className="ingest-form" onSubmit={event => void createWebhook(event)}>
        <label className="run-field">Webhook name
          <input required maxLength={80} value={webhookName} disabled={webhookBusy}
            onChange={event => setWebhookName(event.target.value)} placeholder="Release notifications" />
        </label>
        <label className="run-field">Channel suffix
          <input required maxLength={40} pattern="[a-z0-9-]{1,40}" value={webhookSuffix} disabled={webhookBusy}
            onChange={event => setWebhookSuffix(event.target.value)} placeholder="releases" />
        </label>
        <label className="run-field">Format
          <select value={webhookFormat} disabled={webhookBusy}
            onChange={event => setWebhookFormat(event.target.value as WebhookFormat)}>
            <option value="brain">Open Brain</option>
            <option value="github">GitHub</option>
          </select>
        </label>
        <button className="primary-button" disabled={webhookBusy || !webhooks}>
          {webhookBusy ? "Working…" : "Create webhook"}
        </button>
      </form>
      {createdWebhook && (
        <div className="panel-card" aria-label="One-time webhook secret">
          <strong>You won’t see this secret again.</strong>
          <p className="connection-meta">Copy and save it in the sending system now.</p>
          <div className="connection-row">
            <code>{createdWebhook.url}</code>
            <button className="secondary-button" type="button"
              onClick={() => void copyWebhookValue(createdWebhook.url, "Webhook URL")}>
              {copiedWebhookValue === "Webhook URL copied" ? "Copied URL" : "Copy URL"}
            </button>
          </div>
          <div className="connection-row">
            <code>{createdWebhook.secret}</code>
            <button className="secondary-button" type="button"
              onClick={() => void copyWebhookValue(createdWebhook.secret, "Webhook secret")}>
              {copiedWebhookValue === "Webhook secret copied" ? "Copied secret" : "Copy secret"}
            </button>
          </div>
        </div>
      )}
      {webhookNotice && <p role="status">{webhookNotice}</p>}
      {webhookError && <p role="alert">{webhookError}</p>}
    </section>
    <h2>Channel policies</h2>
    <p>Channels default to mentions. Owners and admins can change how the Brain responds to new events.</p>
    {!rows && !error && <p role="status">Loading policies…</p>}
    {rows?.map(row => <button key={row.channel} className="run-row" disabled={busy}
      onClick={() => { setChannelInput(row.channel); edit(row); }}>
      <strong>{row.channel}</strong><span>{row.mode} · {Math.round(row.min_confidence * 100)}% minimum</span><ChevronRight size={16}/>
    </button>)}
    {rows && <form className="policy-form" onSubmit={event => { event.preventDefault(); void save(); }}>
      <label className="run-field">Channel
        <input required maxLength={120} placeholder="#engineering" disabled={busy} value={channelInput}
          onChange={e => changeChannel(e.target.value)} />
      </label>
      <label className="run-field">Mode
        <select value={draft.mode} disabled={busy} onChange={e => edit({ ...draft, mode: e.target.value as ChannelPolicy["mode"] })}>
          <option value="off">Off</option><option value="mentions">Mentions</option>
          <option value="contextual">Contextual</option><option value="proactive">Proactive</option>
        </select>
      </label>
      {(["min_confidence", "answer_threshold"] as const).map(key => <label className="run-field" key={key}>
        {key === "min_confidence" ? "Minimum confidence" : "Answer threshold"} · {Math.round(draft[key] * 100)}%
        <input type="range" min="0" max="1" step="0.01" value={draft[key]} disabled={busy}
          onChange={e => edit({ ...draft, [key]: e.target.valueAsNumber })}/>
      </label>)}
      {(["allow_investigate", "react"] as const).map(key => <label key={key}>
        <input type="checkbox" checked={draft[key]} disabled={busy} onChange={e => edit({ ...draft, [key]: e.target.checked })}/>
        {key === "react" ? "Allow reactions" : "Allow investigation"}
      </label>)}
      <button className="primary-button" disabled={busy || !draft.channel.trim()}>{busy ? "Saving…" : "Save policy"}</button>
    </form>}
    {notice && <p role="status">{notice}</p>}
    {error && <div role="alert">{error} {rows
      ? <button className="link-button" disabled={busy} onClick={reloadPolicy}>Reload policy</button>
      : <button className="link-button" onClick={() => setReload(r => r + 1)}>Retry</button>}
    </div>}
  </section>;
}
