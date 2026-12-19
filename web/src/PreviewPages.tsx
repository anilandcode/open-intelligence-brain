import { ChangeEvent, FormEvent, useEffect, useMemo, useState } from "react";
import { Activity, ArrowRight, Brain, KeyRound, LockKeyhole, Search, Sparkles, UploadCloud } from "lucide-react";
import type { ChatImportPreview, ChatImportResult, WorkspacePolicy } from "./api";
import { useBrainClient } from "./client";
import { Detail } from "./Detail";
import { PanelTabs, Panel as TabPanel } from "./PanelTabs";
import { Selection } from "./ListToolbar";
import { LayoutGroup } from "motion/react";
import GraphPreview from "./GraphPreview";
import type { View } from "./routes";

type Props = { view: View; demo: boolean; onNavigate: (view: View) => void; onImported?: () => Promise<void>; theme: "light" | "dark"; onTheme: (theme: "light" | "dark") => void; settingsSection?: string };
const providers = [
  { name: "GitHub", kind: "Developer", detail: "Repository documentation and decisions", icon: "GH" },
  { name: "Google Drive", kind: "Workspace", detail: "Documents and shared files", icon: "GD" },
  { name: "Notion", kind: "Workspace", detail: "Pages and team knowledge", icon: "N" },
  { name: "OneDrive", kind: "Workspace", detail: "Organization files", icon: "OD" },
  { name: "Web URL", kind: "Web", detail: "Public articles and pages", icon: "↗" },
];
const requests = [
  { id: "req-a31", operation: "Search", status: "Success", latency: "42 ms", time: "10:42", detail: "Returned three cited knowledge items" },
  { id: "req-a30", operation: "Capture", status: "Success", latency: "210 ms", time: "10:38", detail: "Created a new versioned source" },
  { id: "req-a29", operation: "Ask", status: "Unavailable", latency: "Not available", time: "10:21", detail: "No answer generated because retrieval was unavailable" },
];
const turns = [
  { id: "turn-01", title: "What did we decide about onboarding?", actor: "Research agent", time: "Today, 10:42", status: "Sample" },
  { id: "turn-02", title: "Summarize the launch retrospective", actor: "Codex", time: "Yesterday, 16:18", status: "Sample" },
];

function Banner({ demo, children }: { demo: boolean; children?: React.ReactNode }) { return <div className="preview-banner"><Sparkles size={16}/><strong>{demo ? "Demo workspace" : "Design preview"}</strong><span>{children ?? "This interface uses synthetic data. Changes here stay in your browser and do not reach the Brain API."}</span></div>; }
function Panel({ title, children, action }: { title: string; children: React.ReactNode; action?: React.ReactNode }) { return <section className="preview-panel"><header><h2>{title}</h2>{action}</header>{children}</section>; }

function Row({ children, onClick }: { children: React.ReactNode; onClick?: () => void }) { return <button type="button" className="preview-row" onClick={onClick}>{children}<ArrowRight size={16}/></button>; }

function ChatImportPanel({
  onNavigate,
  onImported,
}: {
  onNavigate: (view: View) => void;
  onImported?: () => Promise<void>;
}) {
  const client = useBrainClient();
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ChatImportPreview | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [includeAssistant, setIncludeAssistant] = useState(false);
  const [sensitivity, setSensitivity] = useState("private");
  const [result, setResult] = useState<ChatImportResult | null>(null);
  const [busy, setBusy] = useState<"preview" | "import" | "">("");
  const [error, setError] = useState("");

  async function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    const selectedFile = event.currentTarget.files?.[0];
    if (!selectedFile) return;
    setFile(selectedFile);
    setPreview(null);
    setSelectedIds([]);
    setResult(null);
    setError("");
    setBusy("preview");
    try {
      const response = await client.previewChatImport(selectedFile);
      setPreview(response);
      setSelectedIds(response.conversations.map((conversation) => conversation.external_id));
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Chat preview failed.");
    } finally {
      setBusy("");
    }
  }

  function selectAll(selected: boolean) {
    setSelectedIds(
      selected ? preview?.conversations.map((conversation) => conversation.external_id) ?? [] : [],
    );
  }

  function toggleSelected(externalId: string) {
    setSelectedIds((current) =>
      current.includes(externalId)
        ? current.filter((id) => id !== externalId)
        : [...current, externalId],
    );
  }

  async function handleImport() {
    if (busy || !file || selectedIds.length === 0 || selectedIds.length > 500) return;
    setBusy("import");
    setError("");
    try {
      const imported = await client.importChats(
        file,
        selectedIds,
        includeAssistant,
        sensitivity,
      );
      setResult(imported);
      await onImported?.();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Chat import failed.");
    } finally {
      setBusy("");
    }
  }

  const proposalCount = result?.created.reduce((total, item) => total + item.proposals, 0) ?? 0;

  return (
    <Panel title="Import a ChatGPT or Claude export">
      <div className="chat-import-panel">
        <label className="file-preview">
          Choose a .zip or .json export
          <input
            type="file"
            accept=".zip,.json,application/zip,application/json"
            aria-label="Choose a ChatGPT or Claude export"
            onChange={handleFileChange}
          />
        </label>
        {file && <span className="field-help">Selected: {file.name}</span>}
        {busy === "preview" && <p role="status">Reading conversation preview…</p>}
        {error && <p role="alert" className="inline-error">{error}</p>}

        {preview && (
          <>
            <p className="muted-line">
              {preview.provider === "chatgpt" ? "ChatGPT" : "Claude"} export · {preview.total} readable conversation{preview.total === 1 ? "" : "s"}
            </p>
            {preview.unreadable.length > 0 && (
              <p className="chat-import-warning" role="status">
                {preview.unreadable.length} conversation{preview.unreadable.length === 1 ? "" : "s"} couldn&apos;t be read and will be skipped.
              </p>
            )}
            <div className="chat-import-selection">
              <div className="chat-import-selection__actions">
                <button type="button" className="secondary-button" onClick={() => selectAll(true)}>Select all</button>
                <button type="button" className="secondary-button" onClick={() => selectAll(false)}>Select none</button>
              </div>
              <ul className="chat-import-list">
                {preview.conversations.map((conversation) => (
                  <li key={conversation.external_id}>
                    <label>
                      <input
                        type="checkbox"
                        checked={selectedIds.includes(conversation.external_id)}
                        onChange={() => toggleSelected(conversation.external_id)}
                        aria-label={`Select ${conversation.title}`}
                      />
                      <span>
                        <strong>{conversation.title}</strong>
                        <small>
                          {conversation.created_at ? new Date(conversation.created_at).toLocaleDateString() : "Date unavailable"}
                          {" · "}{conversation.user_turns} your messages
                          {" · "}{conversation.chars.toLocaleString()} characters
                        </small>
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
            </div>
            {selectedIds.length > 500 && (
              <p role="alert" className="inline-error">Select 500 or fewer conversations before importing.</p>
            )}
            <label className="chat-import-option">
              <input
                type="checkbox"
                checked={includeAssistant}
                onChange={(event) => setIncludeAssistant(event.currentTarget.checked)}
              />
              Include the assistant&apos;s replies
            </label>
            <span className="field-help">By default, only your own words are imported.</span>
            <label className="chat-import-visibility">
              Visibility
              <select
                aria-label="Visibility"
                value={sensitivity}
                onChange={(event) => setSensitivity(event.currentTarget.value)}
              >
                <option value="private">Private</option>
                <option value="internal">Internal</option>
                <option value="public">Public</option>
              </select>
            </label>
            <button
              type="button"
              className="primary-button"
              disabled={busy !== "" || selectedIds.length === 0 || selectedIds.length > 500}
              onClick={handleImport}
            >
              {busy === "import"
                ? "Importing…"
                : `Import ${selectedIds.length} conversation${selectedIds.length === 1 ? "" : "s"}`}
            </button>
          </>
        )}

        {result && (
          <section className="chat-import-result" aria-label="Import results">
            <p role="status">
              Created {result.created.length} source part{result.created.length === 1 ? "" : "s"} with {proposalCount} new proposal{proposalCount === 1 ? "" : "s"}.
            </p>
            <button type="button" className="secondary-button" onClick={() => onNavigate("inbox")}>
              Review {proposalCount} new proposals
            </button>
            {result.skipped.length > 0 && (
              <div>
                <h3>Skipped conversations</h3>
                <ul className="chat-import-skipped">
                  {result.skipped.map((item, index) => (
                    <li key={`${item.external_id ?? "unknown"}-${index}`}>
                      <strong>{item.title || item.external_id || "Untitled conversation"}</strong>
                      <span>{item.reason}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </section>
        )}
      </div>
    </Panel>
  );
}

function GovernanceSettingsPanel({ demo }: { demo: boolean }) {
  const client = useBrainClient();
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [reindexing, setReindexing] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [policy, setPolicy] = useState<WorkspacePolicy>({
    auto_approve_enabled: false,
    allowed_types: ["fact", "preference"],
    max_sensitivity: "internal",
    require_critic_approval: true,
    disallow_conflicts: true,
  });

  useEffect(() => {
    client.getWorkspacePolicy("default")
      .then(p => { setPolicy(p); setLoading(false); })
      .catch(err => { setError(err instanceof Error ? err.message : "Failed to load policy"); setLoading(false); });
  }, [client]);

  async function handleSave() {
    setSaving(true);
    setNotice("");
    setError("");
    try {
      const updated = await client.updateWorkspacePolicy("default", policy);
      setPolicy(updated);
      setNotice(demo ? "Sample policy held locally in this browser." : "Workspace auto-approval governance policy saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update policy");
    } finally {
      setSaving(false);
    }
  }

  async function handleReindex() {
    setReindexing(true);
    setNotice("");
    setError("");
    try {
      const res = await client.reindexKnowledge();
      setNotice(`Knowledge index synchronized: ${res.embedded} embedded, ${res.fts_synced} full-text search indexed.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reindex knowledge");
    } finally {
      setReindexing(false);
    }
  }

  const toggleType = (t: string) => {
    setPolicy(p => ({
      ...p,
      allowed_types: p.allowed_types.includes(t)
        ? p.allowed_types.filter(x => x !== t)
        : [...p.allowed_types, t],
    }));
  };

  if (loading) return <Panel title="Auto-Approval Governance"><p className="panel-intro">Loading workspace governance policy…</p></Panel>;

  return (
    <>
      <Panel title="Auto-Approval Policy Governance" action={<span className="status-pill">{policy.auto_approve_enabled ? "Active" : "Disabled"}</span>}>
        <p className="panel-intro">
          Deterministic evaluation engine gates candidate proposals before they enter canonical memory. No LLM prompts or hallucinations can bypass these hard criteria.
        </p>

        <label className="toggle-row">
          <span>
            <strong>Deterministic Auto-Approval</strong>
            <small>Automatically mint canonical knowledge for proposals passing all 4 quality criteria.</small>
          </span>
          <input
            type="checkbox"
            checked={policy.auto_approve_enabled}
            onChange={e => setPolicy({ ...policy, auto_approve_enabled: e.target.checked })}
          />
        </label>

        <div className="setting-row">
          <div>
            <strong>Sensitivity Ceiling</strong>
            <p>Maximum classification level allowed for unattended auto-approval.</p>
          </div>
          <select
            value={policy.max_sensitivity}
            onChange={e => setPolicy({ ...policy, max_sensitivity: e.target.value })}
            aria-label="Maximum sensitivity"
          >
            <option value="public">Public only (Safest)</option>
            <option value="internal">Public + Internal (Standard)</option>
            <option value="private">All levels including Private</option>
          </select>
        </div>

        <div className="setting-row" style={{ display: "block" }}>
          <strong>Allowed Knowledge Types</strong>
          <p style={{ marginBottom: "10px" }}>Only proposals matching these types qualify for auto-approval:</p>
          <div style={{ display: "flex", gap: "14px", flexWrap: "wrap", marginTop: "8px" }}>
            {["fact", "preference", "decision", "observation"].map(t => (
              <label key={t} style={{ display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "12px", cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={policy.allowed_types.includes(t)}
                  onChange={() => toggleType(t)}
                />
                <span style={{ textTransform: "capitalize" }}>{t}</span>
              </label>
            ))}
          </div>
        </div>

        <label className="toggle-row">
          <span>
            <strong>Critic Integrity Guard</strong>
            <small>Reject auto-approval if the extraction critic notes any ambiguity or hallucination warning.</small>
          </span>
          <input
            type="checkbox"
            checked={policy.require_critic_approval}
            onChange={e => setPolicy({ ...policy, require_critic_approval: e.target.checked })}
          />
        </label>

        <label className="toggle-row">
          <span>
            <strong>Conflict Radar Guard</strong>
            <small>Reject auto-approval if ingestion detects a contradiction or conflict with existing knowledge.</small>
          </span>
          <input
            type="checkbox"
            checked={policy.disallow_conflicts}
            onChange={e => setPolicy({ ...policy, disallow_conflicts: e.target.checked })}
          />
        </label>

        <div style={{ padding: "16px", display: "flex", gap: "10px", borderTop: "1px solid var(--line)" }}>
          <button className="primary-button" disabled={saving} onClick={handleSave}>
            {saving ? "Saving…" : "Save Governance Policy"}
          </button>
        </div>
      </Panel>

      <Panel title="Search & Vector Index Management">
        <p className="panel-intro">
          Synchronize SQLite FTS5 full-text search indexes and re-embed all canonical knowledge items.
        </p>
        <div style={{ padding: "16px" }}>
          <button className="secondary-button" disabled={reindexing} onClick={handleReindex}>
            {reindexing ? "Reindexing…" : "Reindex Knowledge & Vectors"}
          </button>
        </div>
      </Panel>

      {notice && <p role="status" className="inline-notice">{notice}</p>}
      {error && <p role="alert" className="inline-error">{error}</p>}
    </>
  );
}

function PreviewContent({ view, demo, onNavigate, onImported, theme, onTheme, settingsSection = "General" }: Props) {
  const client = useBrainClient();
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState(view === "import" ? "Text" : view === "agents" ? "Hermes" : view === "settings" ? "General" : "All");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [importError, setImportError] = useState("");
  const [draftKeys, setDraftKeys] = useState<Array<{ name: string; scope: string; expiry: string }>>([]);
  const [policy, setPolicy] = useState({ recommendations: false, reminders: false });

  const filteredProviders = useMemo(() => providers.filter(p => `${p.name} ${p.kind}`.toLowerCase().includes(search.toLowerCase()) && (tab === "All" || p.kind === tab)), [search, tab]);
  const selectedProvider = providers.find(p => p.name === selected);
  const selectedRequest = requests.find(r => r.id === selected);
  const selectedTurn = turns.find(t => t.id === selected);

  async function importText(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    setBusy(true); setImportError(""); setNotice("");
    try {
      await client.createSource({ title: String(data.get("title")), kind: String(data.get("kind")), sensitivity: String(data.get("sensitivity")), content: String(data.get("content")) });
      await onImported?.();
      setNotice(demo ? "Sample source captured locally. Review its proposal in Inbox." : "Source captured. Review its proposals in Inbox.");
      form.reset();
    } catch (error) { setImportError(error instanceof Error ? error.message : "Import failed. Your text is still here; try again."); }
    finally { setBusy(false); }
  }

  if (view === "import") {
    const importFileTab = demo ? "Files" : "ChatGPT / Claude";
    return (
      <div className="preview-page narrow-page">
        {demo && <Banner demo />}
        <PanelTabs label="Import method" value={tab} onChange={next => { setNotice(""); setTab(next); }}
          options={[{value: "Text", label: "Text"}, {value: "files", label: importFileTab}, {value: "URL", label: "URL"}]}>
        <TabPanel value="Text">
          <Panel title="Capture original text">
            <form className="import-form" onSubmit={importText}>
              <label>
                Title
                <input
                  name="title"
                  required
                  minLength={3}
                  maxLength={240}
                  placeholder="e.g. Founder interview, September"
                />
              </label>
              <div className="form-pair">
                <label>
                  Source type
                  <select name="kind" defaultValue="note">
                    <option value="note">Note</option>
                    <option value="research">Research</option>
                    <option value="interview">Interview</option>
                    <option value="decision">Decision</option>
                  </select>
                </label>
                <label>
                  Visibility
                  <select name="sensitivity" defaultValue="private">
                    <option value="private">Private</option>
                    <option value="internal">Internal</option>
                    <option value="public">Public</option>
                  </select>
                </label>
              </div>
              <label>
                Source content
                <textarea
                  name="content"
                  required
                  minLength={20}
                  maxLength={100000}
                  rows={10}
                  placeholder="Paste original material here…"
                />
              </label>
              <p className="muted-line">
                The original is preserved. Extracted ideas enter your review inbox.
              </p>
              {importError && <p role="alert" className="inline-error">{importError}</p>}
              <button className="primary-button" disabled={busy}>
                {busy ? "Capturing…" : "Capture and extract"}
              </button>
            </form>
          </Panel>
        </TabPanel>
        <TabPanel value="files">
          {demo ? (
            <Panel title="Import files">
              <div className="preview-empty">
                <UploadCloud size={32} />
                <h3>File import preview</h3>
                <p>
                  A staged upload area is shown for design review. File processing is not connected yet.
                </p>
                <label className="file-preview">
                  Choose local files
                  <input
                    type="file"
                    multiple
                    onChange={(event) =>
                      setNotice(
                        `${event.target.files?.length ?? 0} file(s) selected locally. Nothing uploaded.`,
                      )
                    }
                  />
                </label>
              </div>
            </Panel>
          ) : (
            <ChatImportPanel onNavigate={onNavigate} onImported={onImported} />
          )}
        </TabPanel>
        <TabPanel value="URL">
          <Panel title="Add a URL">
            <div className="preview-empty">
              <UploadCloud size={32} />
              <h3>URL import preview</h3>
              <p>
                A URL field is shown for design review. Web ingestion is not connected yet.
              </p>
              <div className="form-pair">
                <input
                  type="url"
                  aria-label="Page URL"
                  placeholder="https://example.com/article"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
                <button
                  className="secondary-button"
                  onClick={() =>
                    setNotice(
                      search ? "URL staged locally. Import is not yet available." : "Enter a URL first.",
                    )
                  }
                >
                  Stage URL
                </button>
              </div>
            </div>
          </Panel>
        </TabPanel>
        </PanelTabs>
        {notice && <p role="status" className="inline-notice">{notice}</p>}
      </div>
    );
  }

  if (view === "workspaces") return <div className="preview-page narrow-page"><Banner demo={demo}>Workspace browsing is a design preview. Tags organize material; they are not authorization boundaries.</Banner><Panel title="Workspaces" action={<button className="secondary-button" onClick={()=>setSelected("New workspace")}>New workspace · Preview</button>}><div className="preview-table-head"><span>Workspace</span><span>Knowledge</span><span>Activity</span></div><Row onClick={()=>setSelected("Personal Brain")}><strong>Personal Brain</strong><span>63 approved items</span><small>Today</small></Row><Row onClick={()=>setSelected("Product research")}><strong>Product research</strong><span>18 approved items</span><small>Yesterday</small></Row></Panel>{selected && <Detail title={selected} onClose={()=>setSelected(null)}><p>Sample workspace details and member roles. Management actions are not connected.</p><div className="detail-stat"><span>Sources</span><strong>24</strong></div><div className="detail-stat"><span>Approved knowledge</span><strong>63</strong></div></Detail>}</div>;


  if (view === "graph") return <div className="preview-page graph-page"><Banner demo={demo}/><GraphPreview/></div>;

  if (view === "connectors") return <div className="preview-page narrow-page"><Banner demo={demo}>Provider configuration is a preview. No OAuth or synchronization occurs.</Banner><div className="preview-toolbar"><div className="tabs">{["All", "Developer", "Workspace", "Web"].map(x=><button className={tab===x?"active":""} key={x} onClick={()=>setTab(x)}>{x}</button>)}</div><label className="search-field"><Search size={17}/><input type="search" value={search} onChange={e=>setSearch(e.target.value)} placeholder="Search connectors"/></label></div><Panel title="Available providers">{filteredProviders.map(p=><Row key={p.name} onClick={()=>setSelected(p.name)}><span className="provider-icon">{p.icon}</span><strong>{p.name}</strong><span>{p.detail}</span><small>Preview</small></Row>)}</Panel>{selectedProvider && <Detail title={selectedProvider.name} onClose={()=>setSelected(null)}><p>{selectedProvider.detail}</p><p>Connection settings are designed but not enabled for this Brain. No data will be imported from this provider yet.</p><form className="import-form" onSubmit={e=>{e.preventDefault();setNotice("Configuration preview held locally. No connection or sync was started.")}}><label>{selectedProvider.name === "GitHub" ? "Repository" : "Folder or collection"}<input placeholder={selectedProvider.name === "GitHub" ? "organization/repository" : "Sample collection name"} required/></label><label>Sync scope<select><option>Selected documents only</option><option>Entire collection</option></select></label><label>Visibility<select><option>Private</option><option>Internal</option></select></label><button className="secondary-button">Review configuration preview</button>{notice&&<p role="status" className="inline-notice">{notice}</p>}</form></Detail>}</div>;

  if (view === "api-keys") return <div className="preview-page narrow-page"><Banner demo={demo}>Key creation and revocation are local design previews. No credential is issued.</Banner><Panel title="API keys" action={<button className="secondary-button" onClick={()=>setSelected("Create key")}>Create key · Preview</button>}><div className="preview-table-head"><span>Name</span><span>Scope</span><span>Expires</span></div>{draftKeys.length ? draftKeys.map(k=><Row key={k.name} onClick={()=>setSelected(k.name)}><strong>{k.name}</strong><span>{k.scope}</span><small>{k.expiry}</small></Row>) : <div className="preview-empty"><KeyRound size={28}/><h3>No preview keys yet</h3><p>Try the creation flow to inspect scope and expiry controls. No secret is generated.</p></div>}</Panel>{selected && <Detail title={selected} onClose={()=>setSelected(null)}>{selected==="Create key" ? <form className="import-form" onSubmit={e=>{e.preventDefault();const d=new FormData(e.currentTarget);setDraftKeys(v=>[...v,{name:String(d.get("name")),scope:String(d.get("scope")),expiry:String(d.get("expiry"))}]);setSelected(null);setNotice("Preview key row created locally. No credential was issued.")}}><label>Name<input name="name" required placeholder="Development key"/></label><label>Scope<select name="scope"><option>Read only</option><option>Read and write</option></select></label><label>Expiry<select name="expiry"><option>30 days</option><option>90 days</option></select></label><button className="primary-button">Add preview row</button></form> : <><p>Dummy entry. No credential exists.</p><button className="secondary-button" onClick={()=>{setDraftKeys(draftKeys.filter(k=>k.name!==selected));setSelected(null)}}>Remove preview row</button></>}</Detail>}{notice&&<p role="status" className="inline-notice">{notice}</p>}</div>;

  if (view === "agents") return <div className="preview-page narrow-page"><Banner demo={demo}>Setup follows the repository's documented read-only integration. Connection status is not available here.</Banner><Panel title="Connected agents"><div className="preview-empty"><Brain size={28}/><h3>Connection status unavailable</h3><p>This page does not register or monitor agents.</p></div></Panel><Panel title="Connect an agent"><div className="tabs">{["Hermes", "Codex", "Claude"].map(x=><button key={x} className={tab===x?"active":""} onClick={()=>setTab(x)}>{x}</button>)}</div><div className="setup-steps"><div><span>01</span><div><strong>Register the local stdio server in {tab}</strong><p>Install this project, then enter the command and database location in your client's MCP configuration. Replace the example paths with your own absolute paths.</p><pre>{JSON.stringify({command:"/absolute/path/to/open-intelligence-brain/.venv/bin/open-brain-mcp",args:[],env:{BRAIN_DATABASE_URL:"sqlite:////absolute/path/to/open-intelligence-brain/brain.db"}},null,2)}</pre></div></div><div><span>02</span><div><strong>Verify read-only retrieval</strong><p>Available tools: brain_status, search_brain, ask_brain, list_pending_reviews, inspect_brain_integrity. Only approved knowledge enters canonical search and answers. Approval stays in the console.</p></div></div><div><span>03</span><div><strong>Remote HTTP adapter</strong><p>GET /api/v1/mcp/tools and POST /api/v1/mcp/call require your deployment's X-Brain-Token header. The HTTP adapter is a project-specific API; automatic hosted MCP registration is unsupported in this interface.</p><p>Client-specific registration follows that client's documentation. No credential or shared hosted endpoint is supplied here.</p></div></div></div></Panel></div>;

  if (view === "requests") {
    const matches = requests.filter(r => (tab === "All" || r.operation === tab) && (!search || r.status === search));
    return <div className="preview-page narrow-page">
      <Banner demo={demo}>Request telemetry shown here is synthetic and separate from domain Audit events.</Banner>
      <div className="preview-toolbar">
        <LayoutGroup id="request-operation">
          <div className="tabs ob-choices" role="group" aria-label="Operation filter">
            {["All", "Search", "Capture", "Ask"].map(operation => (
              <button key={operation} aria-pressed={tab === operation} className={tab === operation ? "active" : ""} onClick={() => setTab(operation)}>
                <Selection active={tab === operation}>{operation}</Selection>
              </button>
            ))}
          </div>
        </LayoutGroup>
        <select aria-label="Status filter" value={search} onChange={e => setSearch(e.target.value)}>
          <option value="">All statuses</option><option>Success</option><option>Unavailable</option>
        </select>
      </div>
      <div className="request-metrics" aria-label="All sample requests">
        <div><small>Requests</small><strong>3</strong></div>
        <div><small>Successful</small><strong>2</strong></div>
        <div><small>Avg search latency</small><strong>42 ms</strong></div>
      </div>
      <Panel title="Recent requests">
        <div className="preview-table-head"><span>Operation</span><span>Status</span><span>Latency</span></div>
        {matches.map(r => <Row key={r.id} onClick={() => setSelected(r.id)}><strong>{r.operation}</strong><span>{r.status}</span><small>{r.latency}</small></Row>)}
        {!matches.length && <div className="preview-empty" role="status">
          No matching requests.
          <button className="secondary-button" onClick={() => { setTab("All"); setSearch(""); }}>Reset filters</button>
        </div>}
      </Panel>
      {selectedRequest && <Detail title={selectedRequest.id} onClose={() => setSelected(null)}>
        <p>{selectedRequest.detail}</p>
        <div className="detail-stat"><span>Time</span><strong>{selectedRequest.time}</strong></div>
        <div className="detail-stat"><span>Status</span><strong>{selectedRequest.status}</strong></div>
      </Detail>}
    </div>;
  }

  if (view === "insights") return <div className="preview-page narrow-page"><Banner demo={demo}>This is a sample usage report. Live knowledge counts remain in Analytics.</Banner><Panel title="Sample audience insights"><div className="insight-lead"><div><small>Summary</small><h3>Questions cluster around onboarding and decisions.</h3><p>Illustrative report drawn from synthetic activity. No user profile analysis is running.</p></div><div className="insight-kpis"><div><small>Sample users</small><strong>42</strong></div><div><small>Segments</small><strong>3</strong></div></div></div><div className="insight-bars"><div><span>Onboarding questions</span><b style={{width:"62%"}}/><strong>62%</strong></div><div><span>Decision history</span><b style={{width:"25%"}}/><strong>25%</strong></div><div><span>Other</span><b style={{width:"13%"}}/><strong>13%</strong></div></div></Panel></div>;

  if (view === "turns") return <div className="preview-page narrow-page"><Banner demo={demo}>Turns are example activity. No agent execution is being represented as live.</Banner><Panel title="Activity timeline">{turns.map(t=><Row key={t.id} onClick={()=>setSelected(t.id)}><Activity size={17}/><strong>{t.title}</strong><span>{t.actor}</span><small>{t.time}</small></Row>)}</Panel>{selectedTurn&&<Detail title={selectedTurn.title} onClose={()=>setSelected(null)}><p>{selectedTurn.actor} · {selectedTurn.time}</p><p>Example turn detail with cited context and status. No execution occurred.</p></Detail>}</div>;

  if (view === "proactivity") return <div className="preview-page narrow-page"><Banner demo={demo}>Policy controls are interactive locally only. Nothing is scheduled or saved to the server.</Banner><Panel title="Proactivity policy"><p className="panel-intro">Choose which kinds of suggestions a future Brain may offer.</p><label className="toggle-row"><span><strong>Knowledge recommendations</strong><small>Suggest connections and possible conflicts for review.</small></span><input type="checkbox" checked={policy.recommendations} onChange={e=>setPolicy({...policy,recommendations:e.target.checked})}/></label><label className="toggle-row"><span><strong>Review reminders</strong><small>Remind owners about proposals awaiting a decision.</small></span><input type="checkbox" checked={policy.reminders} onChange={e=>setPolicy({...policy,reminders:e.target.checked})}/></label><button className="secondary-button" onClick={()=>setNotice("Preview policy held in this browser only.")}>Review policy preview</button></Panel>{notice&&<p role="status" className="inline-notice">{notice}</p>}</div>;

  if (view === "settings") return <div className="preview-page narrow-page"><Banner demo={demo}>{demo ? "Appearance is saved in this browser. Administration controls are design previews." : "Workspace administration and deterministic governance policies."}</Banner>{settingsSection === "General" ? <Panel title="Organization"><div className="setting-row"><div><strong>Appearance</strong><p>Choose a comfortable theme for the interface.</p></div><select aria-label="Appearance" value={theme} onChange={e=>onTheme(e.target.value as "light"|"dark")}><option value="dark">Dark</option><option value="light">Light</option></select></div><div className="setting-row"><div><strong>Organization context</strong><p>Default workspace identifier and active organization scope.</p></div><span className="status-pill">Active</span></div></Panel> : settingsSection === "Governance" ? <GovernanceSettingsPanel demo={demo} /> : <Panel title={settingsSection}><div className="preview-empty"><LockKeyhole size={26}/><h3>{settingsSection} administration preview</h3><p>Settings for {settingsSection.toLowerCase()} are not connected in this UI phase.</p></div></Panel>}</div>;

  return null;
}

export function PreviewPage(props: Props) {
  const [entered, setEntered] = useState(props.demo || props.view === "import" || props.view === "settings");
  if (!entered) return <div className="preview-page narrow-page"><section className="preview-panel preview-empty"><LockKeyhole size={28}/><h2>This capability is not connected yet</h2><p>Explore an interactive design preview with synthetic examples. Your workspace records and permissions remain separate.</p><button className="secondary-button" onClick={()=>setEntered(true)}>Explore design preview</button></section></div>;
  return <PreviewContent {...props}/>;
}
