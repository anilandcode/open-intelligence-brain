import { EvidenceCitation } from "./Evidence";
import { FormEvent, ReactNode, type KeyboardEvent as ReactKeyboardEvent, type RefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Activity, Archive, ArrowRight, ArrowUp, ArrowUpDown, ArrowUpRight, AudioLines, BookOpen, Brain, CalendarDays, Check, CheckCircle2, ChevronLeft, ChevronRight, CircleAlert, CircleCheck, CircleDashed, CircleDot, Clock3, Copy, Download, FileText, Fingerprint, History, Inbox, Info, KeyRound, Layers3, MessageSquareText, Mic2, MoreHorizontal, Pencil, Plus, Search, ShieldCheck, Sparkles, TriangleAlert, Upload, X } from "lucide-react";
import { KNOWN_SCOPES, mcpServerUrl } from "./api";
import type { AgentActivity, AgentToken, ChatResult, ConnectedAccount, Draft, DraftDetail, DreamRun, Gardening, Integrity, InterviewSession, InterviewSessionDetail, Knowledge, KnowledgeEdge, KnowledgeRevision, McpCatalogEntry, McpConnection, McpServer, McpServerTool, Overview, Plugin, PluginConnection, PluginOAuthApp, PluginTool, Proposal, RestorePreview, Source, SourceVersion, StagedAction, SyncJob, ToolCall, ToolGrant, ToolPolicy, ToolPolicyChange, ToolRunResult, TransferPreview, VaultStatus } from "./api";
import { useBrainClient } from "./client";
import { AppLogo } from "./AppLogo";
import vellum from "./assets/optimism/vellum.webp";
import { BrainField } from "./motion/BrainField";
import { MotionToggle } from "./motion/MotionToggle";
import { prefersReducedMotion } from "./motion/preference";
import { oauthNavigation } from "./oauthNavigation";
import { formatEntityText, parseEntityText } from "./entities";
import { addDays, calendarDate, dateInput, expiryFromDateInput, fromDateInput, shortDate } from "./dates";
import { GardeningPanel } from "./Gardening";
import { EvalPanel } from "./Eval";
import { TodayPanel, UnansweredPanel } from "./Today";
import { AssignGoal, Operations } from "./Operations";
import { Detail } from "./Detail";
import { useModalDialog } from "./useModalDialog";
import { ListToolbar, Selection } from "./ListToolbar";
import { PanelTabs, Panel as TabPanel } from "./PanelTabs";
import { useMediaQuery } from "./shell/useMediaQuery";
import { LayoutGroup } from "motion/react";
import type { View } from "./routes";
import { Badge } from "@/components/arc/badge/badge";
import { plainText } from "./text";

type BrainSort = "recent" | "revisions" | "attention" | "alpha";

/* Sorts read straight off the stored record — approved_at, revision_count, integrity
   flags — so nothing on screen is inferred or estimated. */
const BRAIN_SORTS: Record<BrainSort, { label: string; compare: (a: Knowledge, b: Knowledge) => number }> = {
  recent: {
    label: "Newest",
    compare: (a, b) => new Date(b.approved_at).getTime() - new Date(a.approved_at).getTime(),
  },
  revisions: {
    label: "Most revised",
    compare: (a, b) =>
      b.revision_count - a.revision_count ||
      new Date(b.approved_at).getTime() - new Date(a.approved_at).getTime(),
  },
  attention: {
    label: "Attention first",
    compare: (a, b) =>
      Number(b.stale || b.conflict_ids.length > 0) - Number(a.stale || a.conflict_ids.length > 0) ||
      b.revision_count - a.revision_count,
  },
  alpha: { label: "A–Z", compare: (a, b) => a.statement.localeCompare(b.statement) },
};

const BRAIN_SORT_ORDER = Object.keys(BRAIN_SORTS) as BrainSort[];

function timeAgo(value: string) {
  const seconds = Math.max(1, Math.floor((Date.now() - new Date(value).getTime()) / 1000));
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
}

export function EmptyState({ icon, title, children }: { icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <section className="empty-state">
      <div className="empty-icon" aria-hidden="true">{icon}</div>
      <h2>{title}</h2>
      <p>{children}</p>
    </section>
  );
}

export function LoadingState() {
  return (
    <div className="ob-loading" role="status" aria-live="polite" aria-label="Loading workspace">
      {[0, 1, 2, 3, 4].map((row) => (
        <div className="ob-loading-row" key={row} aria-hidden="true"><i /><i /></div>
      ))}
    </div>
  );
}

function sourceKindIcon(kind: string): ReactNode {
  switch (kind.trim().toLowerCase()) {
    case "note": return <FileText size={18} aria-hidden="true"/>;
    case "interview": return <AudioLines size={18} aria-hidden="true"/>;
    case "calendar": return <CalendarDays size={18} aria-hidden="true"/>;
    case "document":
    case "file":
    case "pdf": return <BookOpen size={18} aria-hidden="true"/>;
    case "chat":
    case "conversation": return <MessageSquareText size={18} aria-hidden="true"/>;
    default: return <FileText size={18} aria-hidden="true"/>;
  }
}

function homeKindLabel(kind: string) {
  return kind ? kind.charAt(0).toUpperCase() + kind.slice(1) : kind;
}

type HomeActivityTab = "sources" | "approved";

export function OverviewView({
  overview, proposals, knowledge, sources, onNavigate, onAsk,
}: {
  overview: Overview; proposals: Proposal[]; knowledge: Knowledge[]; sources: Source[]; integrity: Integrity | null;
  onNavigate: (view: View, record?: string) => void; onAsk: (question: string) => void; onCapture: () => void;
}) {
  const client = useBrainClient();
  const [question, setQuestion] = useState("");
  const [activeTab, setActiveTab] = useState<HomeActivityTab>("sources");
  const [gardening, setGardening] = useState<Gardening | null>(null);
  const tabRefs = useRef<Record<HomeActivityTab, HTMLButtonElement | null>>({ sources: null, approved: null });
  const attentionCount = gardening?.total ?? 0;
  const sourceReviewCounts = useMemo(() => {
    const counts = new Map<string, number>();
    proposals.forEach((proposal) => counts.set(proposal.source_id, (counts.get(proposal.source_id) ?? 0) + 1));
    return counts;
  }, [proposals]);
  const recentSources = useMemo(() => [...sources]
    .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime())
    .slice(0, 5), [sources]);

  useEffect(() => {
    let live = true;
    client.gardening()
      .then((value) => { if (live) setGardening(Array.isArray(value?.due_for_review) ? value : null); })
      .catch(() => { if (live) setGardening(null); });
    return () => { live = false; };
  }, [client]);

  function handleTabKeyDown(event: ReactKeyboardEvent<HTMLButtonElement>) {
    const currentIndex = activeTab === "sources" ? 0 : 1;
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % 2;
    else if (event.key === "ArrowLeft") nextIndex = (currentIndex + 1) % 2;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = 1;
    if (nextIndex === null) return;
    event.preventDefault();
    const nextTab: HomeActivityTab = nextIndex === 0 ? "sources" : "approved";
    setActiveTab(nextTab);
    tabRefs.current[nextTab]?.focus();
  }

  return (
    <div className="ob-home">
      <section className="ob-home-hero" style={{ backgroundImage: `linear-gradient(90deg, var(--ob-color-hero-shade), var(--ob-color-hero-veil)), url("${vellum}")` }}>
        <div className="ob-home-hero__words">
          <h1>Personal Brain</h1>
          <p className="ob-home-stats" aria-label="Workspace statistics">
            <span className="ob-home-stat"><span className="ob-mark ob-mark--fact" aria-hidden="true"/><strong>{overview.canonical}</strong> approved {overview.canonical === 1 ? "fact" : "facts"}</span>
            <button type="button" className="ob-home-stat" onClick={() => onNavigate("inbox")}><span className="ob-mark ob-mark--held" aria-hidden="true"/><strong>{overview.pending_reviews}</strong> to review</button>
            <button type="button" className="ob-home-stat" onClick={() => onNavigate("sources")}><strong>{overview.sources}</strong> {overview.sources === 1 ? "source" : "sources"}</button>
            {attentionCount > 0 && (
              <button type="button" className="ob-home-stat" aria-controls="gardening" onClick={() => document.getElementById("gardening")?.scrollIntoView({ behavior: prefersReducedMotion() ? "instant" : "smooth", block: "start" })}>
                <strong>{attentionCount}</strong> need attention
              </button>
            )}
          </p>
          <form className="ob-home-ask" onSubmit={(event) => { event.preventDefault(); if (question.trim()) onAsk(question.trim()); }}>
            <label className="sr-only" htmlFor="home-question">Ask a question about anything you've saved</label>
            <input
              id="home-question"
              type="text"
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              placeholder="Ask your Brain…"
            />
            <button className="ob-home-ask-submit" type="submit" aria-label="Ask" disabled={!question.trim()}>
              <span className="ob-home-ask-label">Ask</span><ArrowUp size={17} aria-hidden="true"/>
            </button>
          </form>
        </div>
        <BrainField approved={overview.canonical} held={overview.pending_reviews}/>
        <MotionToggle/>
      </section>

      <Operations compact onNavigate={onNavigate}/>
      <TodayPanel onNavigate={onNavigate}/>

      <section className="ob-home-activity" aria-labelledby="home-activity-heading">
        <div className="ob-home-activity-heading">
          <h2 id="home-activity-heading">Recent activity</h2>
          <button className="ob-home-review-link" type="button" onClick={() => onNavigate("inbox")}>
            <Inbox size={17} aria-hidden="true"/>
            Review queue
            {proposals.length > 0 && <span className="ob-home-count">{proposals.length}</span>}
          </button>
        </div>

        <div className="ob-home-tabs" role="tablist" aria-label="Recent activity">
          <button
            ref={(node) => { tabRefs.current.sources = node; }}
            id="home-tab-sources"
            type="button"
            role="tab"
            aria-selected={activeTab === "sources"}
            aria-controls="home-panel-sources"
            tabIndex={activeTab === "sources" ? 0 : -1}
            onClick={() => setActiveTab("sources")}
            onKeyDown={handleTabKeyDown}
          >Sources</button>
          <button
            ref={(node) => { tabRefs.current.approved = node; }}
            id="home-tab-approved"
            type="button"
            role="tab"
            aria-selected={activeTab === "approved"}
            aria-controls="home-panel-approved"
            tabIndex={activeTab === "approved" ? 0 : -1}
            onClick={() => setActiveTab("approved")}
            onKeyDown={handleTabKeyDown}
          >Recently approved</button>
        </div>

        <div id="home-panel-sources" className="ob-home-tabpanel" role="tabpanel" aria-labelledby="home-tab-sources" tabIndex={0} hidden={activeTab !== "sources"}>
          {sources.length > 0 ? (
            <div className="ob-home-rows">
              {recentSources.map((source) => {
                const reviewCount = sourceReviewCounts.get(source.id) ?? 0;
                const statusId = `home-source-status-${source.id}`;
                return (
                  <button key={source.id} className="ob-home-row ob-home-source-row" type="button" aria-label={`Open source: ${source.title}`} aria-describedby={statusId} onClick={() => onNavigate("sources", source.id)}>
                    <span className="ob-home-source-icon">{sourceKindIcon(source.kind)}</span>
                    <span className="ob-home-source-main">
                      <strong className="ob-home-row-title" title={source.title}>{source.title}</strong>
                      <span className="ob-home-source-meta">
                        <span className="ob-home-source-kind">{homeKindLabel(source.kind)}</span>
                        <span className="ob-home-source-meta-divider" aria-hidden="true">·</span>
                        <span id={statusId} className={reviewCount > 0 ? "ob-home-review-status ob-home-review-status--pending" : "ob-home-review-status"}>
                          {reviewCount > 0 ? <><span className="ob-home-marker" aria-hidden="true"/>{reviewCount} to review</> : <><CircleCheck size={15} aria-hidden="true"/>Up to date</>}
                        </span>
                      </span>
                    </span>
                    <time className="ob-home-row-time" dateTime={source.created_at}>{timeAgo(source.created_at)}</time>
                    <ChevronRight className="ob-home-row-chevron" size={17} aria-hidden="true"/>
                  </button>
                );
              })}
            </div>
          ) : <EmptyState icon={<Archive />} title="No sources yet">Captured originals will appear here.</EmptyState>}
          <button className="ob-home-footer-link" type="button" onClick={() => onNavigate("sources")}>All sources <ArrowRight size={16} aria-hidden="true"/></button>
        </div>

        <div id="home-panel-approved" className="ob-home-tabpanel" role="tabpanel" aria-labelledby="home-tab-approved" tabIndex={0} hidden={activeTab !== "approved"}>
          {knowledge.length > 0 ? (
            <div className="ob-home-rows">
              {knowledge.slice(0, 5).map((item) => (
                <button key={item.id} className="ob-home-row ob-home-approved-row" type="button" onClick={() => onNavigate("brain", item.id)}>
                  <span className="ob-home-approved-main">
                    <strong className="ob-home-row-title" title={plainText(item.statement)}>{plainText(item.statement)}</strong>
                    <span className="ob-home-approved-mobile-meta">{homeKindLabel(item.type)} · v{item.version} · {timeAgo(item.approved_at)}</span>
                  </span>
                  <span className="ob-home-approved-kind">{homeKindLabel(item.type)}</span>
                  <span className="ob-home-approved-version">v{item.version}</span>
                  <time className="ob-home-row-time" dateTime={item.approved_at}>{timeAgo(item.approved_at)}</time>
                  {needsAttention(item)
                    ? <TriangleAlert className="ob-home-row-state ob-home-row-state--attention" size={17} aria-label="Needs attention"/>
                    : <CheckCircle2 className="ob-home-row-state" size={17} aria-label="Verified"/>}
                </button>
              ))}
            </div>
          ) : <EmptyState icon={<BookOpen />} title="No canonical knowledge">Approve a proposal to begin building the Brain.</EmptyState>}
          <button className="ob-home-footer-link" type="button" onClick={() => onNavigate("brain")}>All knowledge <ArrowRight size={16} aria-hidden="true"/></button>
        </div>
      </section>

      <div id="gardening"><GardeningPanel report={gardening}/></div>
    </div>
  );
}

function SortHeader({ label, sortKey, sort, onSort, numeric }: {
  label: string; sortKey: string; sort: { key: string; dir: "asc" | "desc" };
  onSort: (key: string) => void; numeric?: boolean;
}) {
  const active = sort.key === sortKey;
  return (
    <th scope="col" className={numeric ? "num" : undefined} aria-sort={active ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
      <button type="button" className={`sort-button ${active ? "sort-button--active" : ""}`} onClick={() => onSort(sortKey)}>
        {label}<ArrowUpDown size={13} aria-hidden="true" data-dir={active ? sort.dir : "none"} />
      </button>
    </th>
  );
}

type SortableRow = { [key: string]: string | number };

function useSortedRows<T extends SortableRow>(rows: T[], initialKey: string, initialDir: "asc" | "desc" = "desc") {
  const [sort, setSort] = useState<{ key: string; dir: "asc" | "desc" }>({ key: initialKey, dir: initialDir });
  const sorted = useMemo(() => {
    const copy = [...rows];
    copy.sort((a, b) => {
      const av = a[sort.key];
      const bv = b[sort.key];
      const cmp = typeof av === "number" && typeof bv === "number" ? av - bv : String(av).localeCompare(String(bv));
      return sort.dir === "asc" ? cmp : -cmp;
    });
    return copy;
  }, [rows, sort]);
  function toggle(key: string) {
    setSort((prev) => ({ key, dir: prev.key === key && prev.dir === "desc" ? "asc" : "desc" }));
  }
  return { sorted, sort, toggle };
}

type Period = "1d" | "7d" | "30d" | "all";

const PERIODS: Array<{ id: Period; label: string }> = [
  { id: "1d", label: "24h" },
  { id: "7d", label: "7d" },
  { id: "30d", label: "30d" },
  { id: "all", label: "All" },
];
const PERIOD_MS: Record<Period, number> = { "1d": 86_400_000, "7d": 604_800_000, "30d": 2_592_000_000, all: 0 };

function filterByPeriod<T extends { created_at: string }>(rows: T[], period: Period): T[] {
  if (period === "all") return rows;
  const cutoff = Date.now() - PERIOD_MS[period];
  return rows.filter((row) => new Date(row.created_at).getTime() >= cutoff);
}

function PeriodFilter({ period, onChange }: { period: Period; onChange: (next: Period) => void }) {
  return (
    <LayoutGroup id="period">
      <div className="segmented ob-choices" role="group" aria-label="Time range">
        {PERIODS.map((option) => (
          <button key={option.id} type="button" aria-pressed={period === option.id} onClick={() => onChange(option.id)}>
            <Selection active={period === option.id}>{option.label}</Selection>
          </button>
        ))}
      </div>
    </LayoutGroup>
  );
}

function Metric({ label, value, detail, icon, tone, share, shareNote }: {
  label: string; value: number; detail: string; icon: ReactNode; tone: string; share?: number; shareNote?: string;
}) {
  const pct = typeof share === "number" ? Math.round(share * 100) : null;
  return (
    <article className={`metric-item metric-item--${tone}`}>
      <span className={`metric-icon metric-icon--${tone}`} aria-hidden="true">{icon}</span>
      <div>
        <small className="metric-label">{label}</small>
        <strong className="metric-value">{value.toLocaleString()}</strong>
        <span className="metric-foot"><span className={`status-dot status-dot--${tone}`} aria-hidden="true" />{detail}</span>
        {pct !== null && (
          <span className="metric-share">
            <span className="bar bar--accent" role="img" aria-label={`${pct}%: ${shareNote ?? detail}`}><span style={{ width: `${pct}%` }} /></span>
            {shareNote && <small>{shareNote}</small>}
          </span>
        )}
      </div>
    </article>
  );
}

export function InboxView({ proposals, canRunDreaming = false, onChanged, onNotice, onError }: { proposals: Proposal[]; canRunDreaming?: boolean; onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void }) {
  const client = useBrainClient();
  const [selectedId, setSelectedId] = useState(proposals[0]?.id ?? "");
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [confirmDismiss, setConfirmDismiss] = useState("");
  const [pane, setPane] = useState<"queue" | "detail">("queue");
  const [busy, setBusy] = useState(false);
  const [sourceDialogProposal, setSourceDialogProposal] = useState<Proposal | null>(null);
  const sourceTriggerRef = useRef<HTMLButtonElement>(null);
  const pagerFocusRef = useRef<{ variant: "desktop" | "mobile"; which: "prev" | "next" } | null>(null);
  // One group per source, in the order sources first appear in the queue, so a
  // reviewer can take what matters from a note and clear the rest together.
  const groups = useMemo(() => {
    const bySource = new Map<string, { sourceId: string; title: string; items: Proposal[] }>();
    for (const proposal of proposals) {
      const group = bySource.get(proposal.source_id) ?? { sourceId: proposal.source_id, title: proposal.source_title, items: [] };
      group.items.push(proposal);
      bySource.set(proposal.source_id, group);
    }
    return [...bySource.values()];
  }, [proposals]);
  const ordered = useMemo(() => groups.flatMap((group) => group.items), [groups]);
  const selected = ordered.find((proposal) => proposal.id === selectedId) ?? ordered[0];
  const selectedIndex = Math.max(0, ordered.findIndex((proposal) => proposal.id === selected?.id));
  const pendingIds = useMemo(() => new Set(proposals.map((proposal) => proposal.id)), [proposals]);
  const checkedIds = useMemo(() => [...checked].filter((id) => pendingIds.has(id)), [checked, pendingIds]);

  useEffect(() => {
    const focus = pagerFocusRef.current;
    if (!focus || !selected?.id) return;
    const pager = document.querySelector(`[data-pager-variant="${focus.variant}"]`);
    const button = pager?.querySelector<HTMLButtonElement>(`[data-pager="${focus.which}"]`);
    const otherButton = pager?.querySelector<HTMLButtonElement>(`[data-pager="${focus.which === "next" ? "prev" : "next"}"]`);
    (button?.disabled ? otherButton : button)?.focus();
    pagerFocusRef.current = null;
  }, [selected?.id]);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (sourceDialogProposal) {
        return;
      }
      const target = event.target as HTMLElement | null;
      if (target?.closest?.("dialog[open]")) {
        return;
      }
      if (["INPUT", "TEXTAREA", "SELECT"].includes(target?.tagName ?? "")) {
        return;
      }
      if (target?.closest?.(".ob-review-scroll, .ob-evidence-panel") && ["ArrowDown", "ArrowUp"].includes(event.key)) {
        return;
      }
      if (event.key === "j" || event.key === "ArrowDown") {
        event.preventDefault();
        const currentIndex = ordered.findIndex((proposal) => proposal.id === (selected?.id ?? ""));
        if (currentIndex < ordered.length - 1) {
          setSelectedId(ordered[currentIndex + 1].id);
          setPane("detail");
        }
      } else if (event.key === "k" || event.key === "ArrowUp") {
        event.preventDefault();
        const currentIndex = ordered.findIndex((proposal) => proposal.id === (selected?.id ?? ""));
        if (currentIndex > 0) {
          setSelectedId(ordered[currentIndex - 1].id);
          setPane("detail");
        }
      } else if (event.key === "x" && selected) {
        event.preventDefault();
        setChecked((prev) => {
          const next = new Set(prev);
          if (next.has(selected.id)) next.delete(selected.id);
          else next.add(selected.id);
          return next;
        });
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [ordered, selected, sourceDialogProposal]);

  if (!selected) return <><DreamingStatus canRun={canRunDreaming} onChanged={onChanged} onNotice={onNotice} onError={onError}/><section className="ob-review-empty"><EmptyState icon={<CheckCircle2 />} title="Your inbox is clear">Every current proposal has been reviewed. Capture new material when you are ready.</EmptyState></section></>;

  function toggle(id: string) {
    setChecked((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  async function decide(action: "approve" | "reject") {
    if (!checkedIds.length) return;
    setBusy(true);
    try {
      const result = await client.reviewProposals(checkedIds, action, action === "reject" ? "Rejected from the review queue selection" : undefined);
      const done = action === "approve" ? result.approved.length : result.rejected.length;
      const skipped = result.skipped.length ? ` ${result.skipped.length} skipped.` : "";
      onNotice(action === "approve" ? `${done} approved to the Brain.${skipped}` : `${done} rejected. Sources are unchanged.${skipped}`);
      setChecked(new Set());
      await onChanged();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Review failed.");
    } finally { setBusy(false); }
  }

  async function dismissRest(sourceId: string, title: string) {
    setBusy(true);
    try {
      const result = await client.dismissSourceProposals(sourceId, "Dismissed the rest of this source from the review queue");
      onNotice(`Dismissed ${result.rejected} remaining from ${title}. The source is unchanged.`);
      setConfirmDismiss("");
      await onChanged();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Dismiss failed.");
    } finally { setBusy(false); }
  }

  function selectProposal(id: string) {
    setSelectedId(id);
    setPane("detail");
    setConfirmDismiss("");
  }

  function moveSelection(offset: number, pager?: { variant: "desktop" | "mobile"; which: "prev" | "next" }) {
    const nextIndex = selectedIndex + offset;
    if (nextIndex < 0 || nextIndex >= ordered.length) return;
    if (pager) pagerFocusRef.current = pager;
    selectProposal(ordered[nextIndex].id);
  }

  const renderPager = (variant: "desktop" | "mobile") => (
    <div className={`ob-review-pager ob-review-pager--${variant}`} data-pager-variant={variant} aria-label="Proposal pagination">
      <button type="button" data-pager="prev" aria-label="Previous proposal" disabled={selectedIndex === 0} onClick={() => moveSelection(-1, { variant, which: "prev" })}>
        <ChevronLeft size={18} aria-hidden="true"/>
      </button>
      <span className="ob-review-pager__position">{selectedIndex + 1} of {ordered.length}</span>
      <button type="button" data-pager="next" aria-label="Next proposal" disabled={selectedIndex >= ordered.length - 1} onClick={() => moveSelection(1, { variant, which: "next" })}>
        <ChevronRight size={18} aria-hidden="true"/>
      </button>
    </div>
  );
  const pager = renderPager("mobile");
  const desktopPager = renderPager("desktop");

  return (
    <section className="ob-review-shell">
      <DreamingStatus canRun={canRunDreaming} onChanged={onChanged} onNotice={onNotice} onError={onError}/>
      <div className="ob-review-mobile-bar">
        {pane === "detail"
          ? <button type="button" className="ob-review-mobile-back" onClick={() => setPane("queue")}><ChevronLeft size={17} aria-hidden="true"/>Back to queue</button>
          : <h2>Queue</h2>}
        {pane === "detail"
          ? pager
          : <span className="ob-queue-count">{proposals.length}</span>}
      </div>
      <div className="ob-review" data-pane={pane}>
      <aside className="ob-review-queue" aria-label="Proposal queue">
        <header className="ob-queue-heading"><h2>Queue</h2><span className="ob-queue-count">{proposals.length}</span></header>
        {checkedIds.length > 0 && (
          <div className="ob-queue-bulk" role="toolbar" aria-label="Selected proposals">
            <span>{checkedIds.length} selected</span>
            <button type="button" className="ob-review-button ob-review-button--secondary" disabled={busy} onClick={() => setChecked(new Set())}>Clear</button>
            <button type="button" className="ob-review-button ob-review-button--danger" disabled={busy} onClick={() => decide("reject")}>Reject</button>
            <button type="button" className="ob-review-button ob-review-button--primary" disabled={busy} onClick={() => decide("approve")}><Check size={14} aria-hidden="true"/>Approve as written</button>
          </div>
        )}
        <div className="ob-queue-list">
          {groups.map((group) => (
            <div key={group.sourceId} className="ob-queue-group" role="group" aria-label={group.title}>
              <div className="ob-queue-group-heading">
                <span className="ob-queue-group-title" title={group.title}><FileText size={15} aria-hidden="true"/><span>{group.title}</span></span>
                <span className="ob-queue-count">{group.items.length}</span>
                <button
                  type="button"
                  className="ob-queue-actions"
                  aria-label={`Actions for ${group.title}`}
                  aria-expanded={confirmDismiss === group.sourceId}
                  aria-controls={`ob-dismiss-${group.sourceId}`}
                  disabled={busy}
                  onClick={() => setConfirmDismiss((current) => current === group.sourceId ? "" : group.sourceId)}
                >
                  <MoreHorizontal size={19} aria-hidden="true"/>
                </button>
              </div>
              {confirmDismiss === group.sourceId && (
                <div className="ob-queue-dismiss" id={`ob-dismiss-${group.sourceId}`}>
                  <p>Reject the {group.items.length} remaining from this source? The source stays unchanged.</p>
                  <div className="ob-queue-dismiss__actions">
                    <button type="button" disabled={busy} onClick={() => setConfirmDismiss("")}>Cancel</button>
                    <button
                      type="button"
                      className="ob-queue-reject"
                      disabled={busy}
                      onClick={() => dismissRest(group.sourceId, group.title)}
                    >
                      Reject {group.items.length}
                    </button>
                  </div>
                </div>
              )}
              {group.items.map((proposal) => {
                const isConflict = Boolean(proposal.conflict_with_id);
                return (
                  <div key={proposal.id} className="ob-queue-item">
                    <input type="checkbox" id={`queue-check-${proposal.id}`} checked={checked.has(proposal.id)} onChange={() => toggle(proposal.id)} aria-label={`Select: ${plainText(proposal.statement)}`} />
                    <button type="button" className="ob-queue-item-button" onClick={() => selectProposal(proposal.id)} aria-current={selected.id === proposal.id ? "page" : undefined}>
                      <span className="ob-queue-item-meta">
                        <span>
                            {proposal.type.charAt(0).toUpperCase() + proposal.type.slice(1)}
                            {proposal.relation === "update" ? " · updates existing" : proposal.relation === "contradiction" ? " · contradicts existing" : ""}
                        </span>
                          {isConflict && (
                            <span className="ob-conflict-badge" title={proposal.conflict_note || "Contradiction detected"}>
                              <TriangleAlert size={10} aria-hidden="true"/>Conflict
                            </span>
                          )}
                      </span>
                      <strong>{plainText(proposal.statement)}</strong>
                    </button>
                  </div>
                );
              })}
            </div>
          ))}
        </div>
      </aside>
      <ReviewEditor key={selected.id} proposal={selected} onChanged={onChanged} onNotice={onNotice} onError={onError} onOpenEvidence={setSourceDialogProposal} sourceTriggerRef={sourceTriggerRef} desktopPager={desktopPager}/>
      {sourceDialogProposal && <SourceEvidenceDialog key={`source-evidence-${sourceDialogProposal.id}`} proposal={sourceDialogProposal} onClose={() => setSourceDialogProposal(null)} sourceTriggerRef={sourceTriggerRef}/>}
      </div>
    </section>
  );
}

function DreamingStatus({ canRun, onChanged, onNotice, onError }: { canRun: boolean; onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void }) {
  const client = useBrainClient();
  const [runs, setRuns] = useState<DreamRun[]>([]);
  const [busy, setBusy] = useState(false);
  const onChangedRef = useRef(onChanged);
  const pollStartedAt = useRef<{ runId: string; timestamp: number } | null>(null);
  useEffect(() => {
    onChangedRef.current = onChanged;
  }, [onChanged]);
  useEffect(() => {
    let live = true;
    client.dreaming().then((value) => { if (live) setRuns(Array.isArray(value) ? value : []); }).catch(() => {});
    return () => { live = false; };
  }, [client]);
  const latest = runs[0];
  const activeRun = latest && (latest.status === "pending" || latest.status === "running")
    ? latest
    : null;
  const activeRunId = activeRun?.id;
  const activeRunStatus = activeRun?.status;
  useEffect(() => {
    if (!activeRunId || (activeRunStatus !== "pending" && activeRunStatus !== "running")) {
      pollStartedAt.current = null;
      return;
    }
    if (pollStartedAt.current?.runId !== activeRunId) {
      pollStartedAt.current = { runId: activeRunId, timestamp: Date.now() };
    }
    const deadline = (pollStartedAt.current?.timestamp ?? Date.now()) + 120_000;
    let live = true;
    let timer: number | undefined;
    const poll = async () => {
      if (!live || Date.now() >= deadline) return;
      try {
        const value = await client.dreaming();
        if (!live) return;
        const refreshed = Array.isArray(value) ? value : [];
        const currentRun = refreshed.find((run) => run.id === activeRunId);
        if (currentRun) setRuns(refreshed.slice(0, 10));
        if (currentRun?.status === "done" || currentRun?.status === "failed") {
          pollStartedAt.current = null;
          if (currentRun.status === "done") await onChangedRef.current();
          return;
        }
      } catch {
        if (live && Date.now() < deadline) timer = window.setTimeout(poll, 3000);
        return;
      }
      if (live && Date.now() < deadline) timer = window.setTimeout(poll, 3000);
    };
    timer = window.setTimeout(poll, 3000);
    return () => {
      live = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [activeRunId, activeRunStatus, client]);
  const last = runs.find((run) => run.status === "done" || run.status === "failed");

  async function runNow() {
    setBusy(true);
    try {
      const run = await client.runDreaming();
      setRuns((current) => [run, ...current].slice(0, 10));
      onNotice("Dreaming pass queued.");
    } catch (error) {
      onError(error instanceof Error ? error.message : "Could not queue a dreaming pass.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="ob-dreaming-status">
      <p>
        {activeRun
          ? `Dreaming pass ${activeRun.status === "pending" ? "queued" : "running"}`
          : last
          ? `Last dreaming pass: ${new Date(last.finished_at ?? last.requested_at).toLocaleString()} — ${last.stats.duplicates_flagged ?? 0} duplicates flagged, ${last.stats.relations_refreshed ?? 0} relations refreshed, ${last.stats.derived_created ?? 0} inferred proposals`
          : "Last dreaming pass: none yet"}
      </p>
      {canRun && <button type="button" className="ob-review-button ob-review-button--secondary" onClick={runNow} disabled={busy}>{busy ? "Queueing…" : "Run now"}</button>}
    </div>
  );
}

function ReviewEditor({ proposal, onChanged, onNotice, onError, onOpenEvidence, sourceTriggerRef, desktopPager }: { proposal: Proposal; onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void; onOpenEvidence: (proposal: Proposal) => void; sourceTriggerRef: RefObject<HTMLButtonElement | null>; desktopPager: ReactNode }) {
  const client = useBrainClient();
  const [statement, setStatement] = useState(proposal.statement);
  const [rationale, setRationale] = useState(proposal.rationale);
  const [supersedeConflict, setSupersedeConflict] = useState(Boolean(proposal.conflict_with_id));
  const [busy, setBusy] = useState(false);
  const [rejectMode, setRejectMode] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const tags = (() => { try { const parsed = JSON.parse(proposal.tags || "[]"); return Array.isArray(parsed) ? (parsed as string[]) : []; } catch { return []; } })();
  const [tagText, setTagText] = useState(tags.join(", "));
  const target = proposal.relation && proposal.relation !== "new" && proposal.target_knowledge_id ? proposal.target_statement || "" : null;
  const [asNew, setAsNew] = useState(false);
  const approvalLabel =
    target !== null && !asNew
      ? proposal.relation === "extends"
        ? "Approve as extension"
        : "Approve as revision"
      : "Approve wording";
  const [entityText, setEntityText] = useState(formatEntityText(proposal.entities));
  const [reviewBy, setReviewBy] = useState(proposal.time_sensitive ? dateInput(addDays(90)) : "");
  const [asOf, setAsOf] = useState("");
  const [expiresAt, setExpiresAt] = useState(proposal.suggested_expires_at?.slice(0, 10) || "");
  const detailsId = `details-${proposal.id}`;
  const [outcome, setOutcome] = useState<"approved" | "rejected">();

  /** Shows the recorded decision before the next proposal takes its place. */
  async function settle(result: "approved" | "rejected") {
    setOutcome(result);
    if (!prefersReducedMotion()) await new Promise((done) => window.setTimeout(done, 260));
  }

  async function approve(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    try {
      const edited = tagText.split(",").map((tag) => tag.trim()).filter(Boolean);
      const parsedEntities = parseEntityText(entityText);
      const dates = {
        review_by: fromDateInput(reviewBy),
        ...(asOf ? { as_of: fromDateInput(asOf) } : {}),
        ...(expiresAt ? { expires_at: expiryFromDateInput(expiresAt, proposal.suggested_expires_at) } : {}),
      };
      if (supersedeConflict && proposal.conflict_with_id) {
        await client.approveProposal(proposal.id, statement, rationale, {
          tags: edited,
          supersedes_knowledge_id: proposal.conflict_with_id,
          as_new: asNew,
          entities: parsedEntities,
          ...dates,
        }, asNew, parsedEntities, dates);
        onNotice(`Proposal approved to Brain (superseded ${proposal.conflict_with_id}).`);
      } else {
        await client.approveProposal(proposal.id, statement, rationale, edited, asNew, parsedEntities, dates);
        if (target !== null && !asNew) {
          onNotice(
            proposal.relation === "extends"
              ? "Approved as a new item that adds detail. Both items stay current."
              : "Approved. The existing item was revised and keeps its history.",
          );
        } else {
          onNotice("Proposal approved and added to canonical knowledge.");
        }
      }
      await settle("approved");
      await onChanged();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Approval failed.");
    } finally { setBusy(false); setOutcome(undefined); }
  }

  async function reject() {
    if (!rejectReason.trim()) return;
    setBusy(true);
    try {
      await client.rejectProposal(proposal.id, rejectReason.trim());
      onNotice("Proposal rejected. The source remains unchanged.");
      await settle("rejected");
      await onChanged();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Rejection failed.");
    } finally { setBusy(false); setOutcome(undefined); }
  }

  return (
    <article className="ob-review-editor" data-outcome={outcome}>
      <form className="ob-review-form" onSubmit={approve}>
        <header className="ob-review-kicker">
          <span className="ob-review-kicker__label"><CircleDashed size={15} aria-hidden="true"/>Proposed {proposal.type.charAt(0).toUpperCase() + proposal.type.slice(1)}</span>
          {proposal.relation === "update" && <span className="ob-review-kicker__badge">Updates existing</span>}
          {proposal.relation === "contradiction" && <span className="ob-review-kicker__badge ob-review-kicker__badge--danger">Contradicts existing</span>}
          {proposal.relation === "extends" && <span className="ob-review-kicker__badge">Adds detail</span>}
          {proposal.inferred && <span className="ob-review-kicker__badge">Inferred</span>}
          {typeof proposal.confidence === "number" && <span className="ob-review-kicker__badge">{Math.round(proposal.confidence * 100)}% confident</span>}
          {desktopPager}
        </header>
        <div className="ob-review-body">
        <div className="ob-review-scroll" role="region" aria-label="Proposal details" tabIndex={0}>
        {(proposal.conflict_with_id || target !== null || proposal.relation === "derives") && (
          <div className="ob-review-panels">
            {proposal.conflict_with_id && (
              <div className="ob-conflict-panel" role="alert">
                <div className="ob-conflict-panel__heading"><TriangleAlert size={16} aria-hidden="true"/><span>Conflict Radar Alert</span></div>
                <p>{proposal.conflict_note || "This proposal contradicts active canonical knowledge."}</p>
                <label>
                  <input type="checkbox" checked={supersedeConflict} onChange={(event) => setSupersedeConflict(event.target.checked)}/>
                  <span>Supersede conflicting item ({proposal.conflict_with_id}) on approval</span>
                </label>
              </div>
            )}
            {target !== null && (
              <div className="ob-relation-panel">
                <p><strong>{proposal.relation === "extends" ? "Adds detail to:" : proposal.relation === "contradiction" ? "This contradicts an approved item:" : "This looks like a change to an approved item:"}</strong> {target}</p>
                <label><input type="checkbox" checked={asNew} onChange={(event) => setAsNew(event.target.checked)}/><span>{proposal.relation === "extends" ? "Approve without an extension link" : "Add as a separate item instead of revising it"}</span></label>
              </div>
            )}
            {proposal.relation === "derives" && (
              <div className="ob-relation-panel">
                <p><strong>Inferred from:</strong></p>
                {proposal.premises?.length ? <ul>{proposal.premises.map((premise) => <li key={premise.id}>{premise.statement}</li>)}</ul> : <p>No readable premises are available.</p>}
              </div>
            )}
          </div>
        )}
        <div className="ob-wording-field">
          <div className="ob-wording-label-row">
            <label className="ob-field-label" htmlFor={`statement-${proposal.id}`}>Proposed wording</label>
            <Pencil size={16} aria-hidden="true"/>
          </div>
          <small className="ob-field-description ob-visually-hidden" id={`statement-help-${proposal.id}`}>Editable before approval</small>
          <textarea
            id={`statement-${proposal.id}`}
            className="ob-wording-input"
            aria-describedby={`statement-help-${proposal.id}`}
            value={statement}
            onChange={(event) => setStatement(event.target.value)}
            rows={4}
            required
            minLength={3}
          />
        </div>
        <div className="ob-review-fields">
          <div className="ob-review-field">
            <label className="ob-field-label" htmlFor={`rationale-${proposal.id}`}>Why we believe this</label>
            <small className="ob-field-description ob-visually-hidden" id={`rationale-help-${proposal.id}`}>Internal reasoning</small>
            <textarea
              id={`rationale-${proposal.id}`}
              className="ob-field-control ob-field-control--textarea"
              aria-describedby={`rationale-help-${proposal.id}`}
              value={rationale}
              onChange={(event) => setRationale(event.target.value)}
              rows={4}
            />
          </div>
          <div className="ob-review-field">
            <label className="ob-field-label" htmlFor={`tags-${proposal.id}`}>Tags</label>
            <small className="ob-field-description ob-visually-hidden" id={`tags-help-${proposal.id}`}>Comma separated. Used to filter the Brain and agent searches.</small>
            <input
              id={`tags-${proposal.id}`}
              className="ob-field-control"
              aria-describedby={`tags-help-${proposal.id}`}
              value={tagText}
              onChange={(event) => setTagText(event.target.value)}
              placeholder="pricing, onboarding"
            />
          </div>
          {proposal.suggested_expires_at && proposal.expiry_phrase && (
            <p className="ob-field-description">
              Temporary: expires {new Date(proposal.suggested_expires_at).toLocaleDateString(undefined, { timeZone: "UTC" })} (from “{proposal.expiry_phrase}”)
            </p>
          )}
          <details className="ob-date-details" open={proposal.time_sensitive || Boolean(proposal.suggested_expires_at) || undefined} id={detailsId}>
            <summary>Dates, people and projects</summary>
            <div className="ob-date-details__fields">
              <div className="ob-review-field">
                <label className="ob-field-label" htmlFor={`as-of-${proposal.id}`}>True as of</label>
                <small className="ob-field-description" id={`as-of-help-${proposal.id}`}>Optional. Leave blank to use the approval date.</small>
                <input id={`as-of-${proposal.id}`} className="ob-field-control" aria-describedby={`as-of-help-${proposal.id}`} type="date" value={asOf} onChange={(event) => setAsOf(event.target.value)}/>
              </div>
              <div className="ob-review-field">
                <label className="ob-field-label" htmlFor={`review-by-${proposal.id}`}>Review by</label>
                <small className="ob-field-description" id={`review-by-help-${proposal.id}`}>{proposal.time_sensitive ? "Suggested: this looks like something that changes." : "Optional. When someone should check it again."}</small>
                <input id={`review-by-${proposal.id}`} className="ob-field-control" aria-describedby={`review-by-help-${proposal.id}`} type="date" value={reviewBy} onChange={(event) => setReviewBy(event.target.value)}/>
              </div>
              <div className="ob-review-field">
                <label className="ob-field-label" htmlFor={`expires-at-${proposal.id}`}>Expires</label>
                <small className="ob-field-description" id={`expires-at-help-${proposal.id}`}>Optional. Clear the date to keep the approved item permanent.</small>
                <input id={`expires-at-${proposal.id}`} className="ob-field-control" aria-describedby={`expires-at-help-${proposal.id}`} type="date" value={expiresAt} onChange={(event) => setExpiresAt(event.target.value)}/>
              </div>
              <div className="ob-review-field">
                <label className="ob-field-label" htmlFor={`entities-${proposal.id}`}>People, companies and projects</label>
                <small className="ob-field-description" id={`entities-help-${proposal.id}`}>Comma separated. Add the kind in brackets: person, company or project. Anything else is a topic.</small>
                <input
                  id={`entities-${proposal.id}`}
                  className="ob-field-control"
                  aria-describedby={`entities-help-${proposal.id}`}
                  value={entityText}
                  onChange={(event) => setEntityText(event.target.value)}
                  placeholder="Dana Lee (person), Acme (company)"
                />
              </div>
            </div>
          </details>
          {proposal.critic_notes && (() => {
            try {
              const notes = JSON.parse(proposal.critic_notes);
              if (!Array.isArray(notes) || notes.length === 0) return null;
              return (
                <div className="ob-critic-panel">
                  <h3>Critic assessment · {notes.length} note{notes.length !== 1 ? "s" : ""}</h3>
                  <ul>
                    {notes.map((note: {severity: string; category: string; message: string}, index: number) => (
                      <li key={index}>
                        {note.severity === "strong" ? <CircleAlert size={14} aria-hidden="true"/> : note.severity === "warning" ? <TriangleAlert size={14} aria-hidden="true"/> : <Info size={14} aria-hidden="true"/>}
                        <span>{note.message}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              );
            } catch { return null; }
          })()}
          {rejectMode && (
            <div className="ob-reject-panel">
              <label className="ob-field-label" htmlFor={`reject-reason-${proposal.id}`}>Why should this proposal be rejected?</label>
              <small className="ob-field-description" id={`reject-reason-help-${proposal.id}`}>The source remains unchanged and the reason is kept in the audit trail.</small>
              <textarea
                id={`reject-reason-${proposal.id}`}
                className="ob-field-control ob-field-control--textarea"
                aria-describedby={`reject-reason-help-${proposal.id}`}
                value={rejectReason}
                onChange={(event) => setRejectReason(event.target.value)}
                minLength={3}
                required
                autoFocus
                placeholder="Not useful, duplicate, or inaccurate…"
              />
              <button className="ob-review-button ob-review-button--danger" type="button" disabled={busy || rejectReason.trim().length < 3} onClick={reject}>Confirm reject</button>
              <button className="ob-review-button ob-review-button--secondary" type="button" disabled={busy} onClick={() => { setRejectMode(false); setRejectReason(""); }}>Cancel</button>
            </div>
          )}
        </div>
        </div>
        <aside className="ob-evidence-panel" role="region" aria-labelledby={`evidence-heading-${proposal.id}`} tabIndex={0}>
          <div className="ob-evidence-heading"><h2 id={`evidence-heading-${proposal.id}`}>Exact evidence</h2><Fingerprint size={17} aria-hidden="true"/></div>
          <div className="ob-evidence-source">
            <button ref={sourceTriggerRef} type="button" aria-label={`Open source ${proposal.source_title}`} onClick={() => onOpenEvidence(proposal)}>
              <FileText size={15} aria-hidden="true"/>
              <span>{proposal.source_title}</span>
              <ArrowUpRight size={16} aria-hidden="true"/>
            </button>
          </div>
          <blockquote>{proposal.source_excerpt}</blockquote>
          <div className="ob-evidence-meta"><ShieldCheck size={15} aria-hidden="true"/>Original preserved · {timeAgo(proposal.created_at)}</div>
          {proposal.summary && <p className="ob-evidence-summary">{proposal.summary}</p>}
        </aside>
        </div>
        <footer className="ob-review-actions">
          <p><ShieldCheck size={15} aria-hidden="true"/>Approval creates an immutable first revision.</p>
          <div className="ob-review-actions__buttons">
            <button className="ob-review-button ob-review-button--secondary" type="button" disabled={busy} onClick={() => setRejectMode(true)}><X size={16} aria-hidden="true"/>Reject</button>
            <button className="ob-review-button ob-review-button--primary" type="submit" disabled={busy}>
              <Check size={17} aria-hidden="true"/>{approvalLabel}
            </button>
          </div>
        </footer>
      </form>
    </article>
  );
}

function SourceEvidenceDialog({ proposal, onClose, sourceTriggerRef }: { proposal: Proposal; onClose: () => void; sourceTriggerRef: RefObject<HTMLButtonElement | null> }) {
  const client = useBrainClient();
  const [versions, setVersions] = useState<SourceVersion[] | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const markRef = useRef<HTMLElement>(null);

  useEffect(() => {
    let active = true;
    void client.sourceVersions(proposal.source_id)
      .then((result) => { if (active) setVersions(result); })
      .catch((requestError) => { if (active) setError(requestError instanceof Error ? requestError.message : "Could not load source versions."); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [client, proposal.source_id]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const trigger = sourceTriggerRef.current;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    closeButtonRef.current?.focus();
    return () => {
      if (dialog.open && typeof dialog.close === "function") dialog.close();
      trigger?.focus();
    };
  }, [sourceTriggerRef]);

  const newestFirst = useMemo(() => versions ? [...versions].sort((a, b) => b.version - a.version || new Date(b.created_at).getTime() - new Date(a.created_at).getTime()) : [], [versions]);
  const matchingVersion = newestFirst.find((version) => proposal.source_excerpt && version.content.includes(proposal.source_excerpt));
  const displayVersion = matchingVersion ?? newestFirst[0];
  const excerptStart = displayVersion && matchingVersion ? displayVersion.content.indexOf(proposal.source_excerpt) : -1;

  useEffect(() => {
    if (excerptStart >= 0 && typeof markRef.current?.scrollIntoView === "function") {
      markRef.current.scrollIntoView({ block: "center" });
    }
  }, [displayVersion?.id, excerptStart]);

  return (
    <dialog
      ref={dialogRef}
      className="ob-source-evidence-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby={`source-evidence-title-${proposal.id}`}
      onCancel={(event) => { event.preventDefault(); onClose(); }}
    >
      <header>
        <h2 id={`source-evidence-title-${proposal.id}`}>{proposal.source_title}</h2>
        <button ref={closeButtonRef} type="button" className="ob-source-evidence-close" aria-label="Close source evidence" onClick={onClose}><X size={20} aria-hidden="true"/></button>
      </header>
      <div className="ob-source-evidence-body" tabIndex={0} role="region" aria-label="Source text">
        {loading && <p role="status">Loading source versions…</p>}
        {error && <p className="ob-source-evidence-error" role="alert">{error}</p>}
        {!loading && !error && versions?.length === 0 && <p role="status">No stored versions of this source.</p>}
        {!loading && !error && displayVersion && (
          <>
            <p className="ob-source-evidence-version">Version {displayVersion.version} of {newestFirst.length} · {calendarDate(displayVersion.created_at)}</p>
            {!matchingVersion && <p className="ob-source-evidence-warning" role="alert">The quoted text isn't in any stored version of this source.</p>}
            <div className="ob-source-evidence-content">
              {excerptStart >= 0 ? (
                <>
                  {displayVersion.content.slice(0, excerptStart)}
                  <mark ref={markRef}>{proposal.source_excerpt}</mark>
                  {displayVersion.content.slice(excerptStart + proposal.source_excerpt.length)}
                </>
              ) : displayVersion.content}
            </div>
          </>
        )}
      </div>
    </dialog>
  );
}

const needsAttention = (item: Knowledge) => item.stale || item.conflict_ids.length > 0 || !!item.due_for_review || !!item.expired;

export function BrainView({ recordId, onSelect, initial, total, onChanged, onNotice, onError }: { recordId?: string; onSelect: (id: string | null) => void; initial: Knowledge[]; total?: number; onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void }) {
  const client = useBrainClient();
  const [query, setQuery] = useState("");
  const selectedId = recordId;
  const [filter, setFilter] = useState<"all" | "attention">("all");
  const [sort, setSort] = useState<BrainSort>("recent");
  const [asOfDate, setAsOfDate] = useState<string>("");
  const [includeSuperseded, setIncludeSuperseded] = useState(false);
  const historyKey = JSON.stringify([asOfDate, includeSuperseded, query]);
  const [historyResult, setHistoryResult] = useState<{ key: string; rows: Knowledge[]; client: typeof client; failed?: boolean }>();
  const historical = Boolean(asOfDate || includeSuperseded);
  const currentHistory = historyResult?.key === historyKey && historyResult.client === client ? historyResult : null;
  const loadingTimeTravel = historical && !currentHistory;
  const [recordFetch, setRecordFetch] = useState<{
    id: string;
    client: typeof client;
    item?: Knowledge;
  } | null>(null);

  useEffect(() => {
    if (!asOfDate && !includeSuperseded) {
      return;
    }
    let cancelled = false;
    const asOfIso = asOfDate ? new Date(asOfDate).toISOString() : undefined;
    client.knowledge(query, { as_of: asOfIso, include_superseded: includeSuperseded })
      .then((data) => {
        if (!cancelled) setHistoryResult({ key: historyKey, rows: data, client });
      })
      .catch((err) => {
        if (cancelled) return;
        setHistoryResult({ key: historyKey, rows: [], client, failed: true });
        onError(err instanceof Error ? err.message : "Failed to load historical knowledge");
      });
    return () => { cancelled = true; };
  }, [asOfDate, includeSuperseded, client, query, onError, historyKey]);

  const items = useMemo(
    () => historical ? currentHistory?.rows ?? [] : initial,
    [historical, currentHistory, initial]
  );
  const listedRecord = items.find(item => item.id === selectedId);

  useEffect(() => {
    if (!selectedId || listedRecord || (recordFetch?.id === selectedId && recordFetch.client === client)) return;
    let cancelled = false;
    Promise.resolve()
      .then(() => client.knowledgeRecord(selectedId))
      .then(item => {
        if (!cancelled) {
          setRecordFetch({
            id: selectedId,
            client,
            item: item.id === selectedId ? item : undefined,
          });
        }
      })
      .catch(() => {
        if (!cancelled) setRecordFetch({ id: selectedId, client });
      });
    return () => { cancelled = true; };
  }, [client, listedRecord, recordFetch, selectedId]);

  const filtered = useMemo(() => {
    const needle = query.toLowerCase().trim();
    const rows = items.filter((item) => {
      const matchesText = !needle || `${item.statement} ${item.rationale} ${item.type} ${item.source_title}`.toLowerCase().includes(needle);
      const matchesFilter = filter === "all" || needsAttention(item);
      return matchesText && matchesFilter;
    });
    return rows.sort(BRAIN_SORTS[sort].compare);
  }, [items, query, filter, sort]);
  const currentRecordFetch = recordFetch && recordFetch.id === selectedId && recordFetch.client === client ? recordFetch : null;
  const selectedRecord = listedRecord ?? currentRecordFetch?.item ?? null;
  const recordLoading = Boolean(selectedId && !listedRecord && !currentRecordFetch);
  const closeDetail = () => {
    setRecordFetch(null);
    onSelect(null);
  };
  function resetHistory() {
    setHistoryResult(undefined);
    setAsOfDate("");
    setIncludeSuperseded(false);
  }

  return (
    <section className="ob-library">
      <ListToolbar label="Search approved knowledge" placeholder="Search knowledge" query={query} onQuery={setQuery}
        choices={[filter === "attention" ? "Needs attention" : "", sort !== "recent" ? BRAIN_SORTS[sort].label : "",
          asOfDate ? `As of ${new Date(asOfDate).toLocaleString()}` : "", includeSuperseded ? "Includes superseded" : ""].filter(Boolean)}
        onReset={() => { setFilter("all"); setSort("recent"); resetHistory(); }}>
        <LayoutGroup id="knowledge">
          <div className="filter-tabs ob-choices" role="group" aria-label="Knowledge filters">
            <button aria-pressed={filter === "all"} onClick={() => setFilter("all")}><Selection active={filter === "all"}>All knowledge {items.length}</Selection></button>
            <button aria-pressed={filter === "attention"} onClick={() => setFilter("attention")}><Selection active={filter === "attention"}>Needs attention {items.filter(needsAttention).length}</Selection></button>
          </div>
        </LayoutGroup>
        <select aria-label="Sort approved knowledge" value={sort} onChange={e => setSort(e.target.value as BrainSort)}>
          {BRAIN_SORT_ORDER.map(key => <option key={key} value={key}>Sort: {BRAIN_SORTS[key].label}</option>)}
        </select>
        <details className="ob-history">
          <summary><History size={16} aria-hidden="true" /> History</summary>
          <div className="time-travel-bar">
            <label>As of <input type="datetime-local" value={asOfDate} onChange={e => { setHistoryResult(undefined); setAsOfDate(e.target.value); }} /></label>
            <label><input type="checkbox" checked={includeSuperseded} onChange={e => { setHistoryResult(undefined); setIncludeSuperseded(e.target.checked); }} /> Include superseded</label>
            {historical && <button className="secondary-button" onClick={resetHistory}>Reset to live</button>}
          </div>
        </details>
      </ListToolbar>
      <div className="ob-result-count" role="status">
        {loadingTimeTravel ? "Loading history…" : historical && currentHistory?.failed ? "History unavailable" :
          <span>{filtered.length} {historical ? "historical" : "canonical"} {filtered.length === 1 ? "item" : "items"}{!historical && total !== undefined && total > items.length ? ` · Showing ${items.length} of ${total}` : ""}</span>}
      </div>
      <div className="knowledge-list knowledge-table">
        <div className="knowledge-table-head"><span>Approved knowledge</span><span>Type</span><span>Source</span><span>Revisions</span></div>
        {filtered.map((item) => (
          <button className="knowledge-table-row" aria-current={selectedId === item.id || undefined} key={item.id} onClick={() => onSelect(item.id)}>
            <strong title={plainText(item.statement)}>{plainText(item.statement)}</strong>
            <span>{item.type}</span>
            <span>{item.source_title}</span>
            <span>v{item.version} · {item.revision_count} {item.revision_count === 1 ? "revision" : "revisions"}{item.valid_to ? " (superseded)" : ""}</span>
            <ChevronRight size={16}/>
          </button>
        ))}
        {filtered.length === 0 && (!historical || (currentHistory && !currentHistory.failed)) && <EmptyState icon={<Search />} title="No approved matches">Try a broader phrase or change the current filter.</EmptyState>}
      </div>
      {selectedId && (
        <Detail key={selectedId} title={selectedRecord ? "Evidence and history" : recordLoading ? "Loading knowledge" : "Knowledge unavailable"} onClose={closeDetail}>
          {selectedRecord ? (
            <KnowledgeCard item={selectedRecord} onSelect={onSelect} onChanged={async () => { await onChanged(); setRecordFetch(null); }} onNotice={onNotice} onError={onError} />
          ) : recordLoading ? <LoadingState /> : (
            <p>This record is not available in the current workspace view. It may have been removed or you may not have access.</p>
          )}
        </Detail>
      )}
    </section>
  );
}

function KnowledgeCard({ item, onSelect, onChanged, onNotice, onError }: { item: Knowledge; onSelect?: (id: string | null) => void; onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void }) {
  const client = useBrainClient();
  const [revisions, setRevisions] = useState<KnowledgeRevision[]>([]);
  const [relations, setRelations] = useState<KnowledgeEdge[]>([]);
  const [relationsLoaded, setRelationsLoaded] = useState(false);
  const [statement, setStatement] = useState(item.statement);
  const [rationale, setRationale] = useState(item.rationale);
  const [changeNote, setChangeNote] = useState("");
  const [saving, setSaving] = useState(false);

  async function loadHistory() {
    if (revisions.length) return;
    try { setRevisions(await client.knowledgeRevisions(item.id)); }
    catch (requestError) { onError(requestError instanceof Error ? requestError.message : "Could not load revision history."); }
  }

  async function loadRelations() {
    if (relationsLoaded) return;
    setRelationsLoaded(true);
    try { setRelations(await client.knowledgeEdges(item.id)); }
    catch (requestError) { setRelationsLoaded(false); onError(requestError instanceof Error ? requestError.message : "Could not load memory relations."); }
  }

  function relationLabel(edge: KnowledgeEdge) {
    if (edge.direction === "outgoing") {
      if (edge.relation === "extends") return "Extends";
      if (edge.relation === "derives") return "Derived from";
      return "Updates";
    }
    if (edge.relation === "extends") return "Extended by";
    if (edge.relation === "derives") return "Supports inferred";
    return "Updated by";
  }

  async function supersede(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    try {
      await client.supersedeKnowledge(item.id, statement, rationale, changeNote);
      onNotice("A new immutable knowledge revision is now canonical.");
      setChangeNote("");
      setRevisions([]);
      await onChanged();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Could not create revision.");
    } finally { setSaving(false); }
  }

  const attention = needsAttention(item);
  const isCanonical = item.status === "canonical";
  const [dates, setDates] = useState({ as_of: dateInput(item.as_of), review_by: dateInput(item.review_by), expires_at: dateInput(item.expires_at) });
  const [dating, setDating] = useState(false);

  async function confirmStillTrue() {
    setDating(true);
    try { await client.markReviewed(item.id, 90); onNotice("Marked as still true. Next review in 90 days."); await onChanged(); }
    catch (requestError) { onError(requestError instanceof Error ? requestError.message : "Could not mark it reviewed."); }
    finally { setDating(false); }
  }

  async function saveDates(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setDating(true);
    try {
      await client.setTimeframe(item.id, { as_of: fromDateInput(dates.as_of), review_by: fromDateInput(dates.review_by), expires_at: fromDateInput(dates.expires_at) });
      onNotice("Dates saved. The wording and its history are unchanged.");
      await onChanged();
    } catch (requestError) { onError(requestError instanceof Error ? requestError.message : "Could not save the dates."); }
    finally { setDating(false); }
  }
  return (
    <article className={`knowledge-card ${attention ? "knowledge-card--attention" : ""}`}>
      <div className="knowledge-card-icon">{attention ? <TriangleAlert size={18} /> : <BookOpen size={18} />}</div>
      <div className="knowledge-card-main">
        <div className="knowledge-card-meta">
          <span className="type-chip">{item.type}</span>
          <span>v{item.version}</span>
          <span>·</span>
          <span>{item.source_title}</span>
          {item.inferred && <span className="ob-review-kicker__badge">Inferred</span>}
          {(item.valid_to || item.superseded_by) && <span className="warning-chip">Replaced</span>}
          {item.valid_from && (
            <span className="type-chip" title={`Valid from: ${item.valid_from}`} style={{ display: "inline-flex", alignItems: "center", gap: "3px" }}>
              <Clock3 size={11} aria-hidden="true" /> From {new Date(item.valid_from).toLocaleDateString()}
            </span>
          )}
          {item.valid_to && (
            <span className="warning-chip" title={`Valid until: ${item.valid_to}`} style={{ background: "var(--danger-soft, #fee2e2)", color: "var(--danger, #b91c1c)" }}>
              Until {new Date(item.valid_to).toLocaleDateString()}
            </span>
          )}
          {item.superseded_by && (
            <button
              type="button"
              className="warning-chip"
              style={{ background: "var(--amber-soft)", color: "var(--amber-dark, #b45309)", cursor: onSelect ? "pointer" : "default", border: "none" }}
              onClick={() => onSelect && onSelect(item.superseded_by!)}
              title="Click to view replacing knowledge item"
            >
              Superseded by {item.superseded_by}
            </button>
          )}
          {item.stale && <span className="warning-chip">Source updated</span>}
          {item.conflict_ids.length > 0 && <span className="warning-chip">Possible conflict</span>}
          {item.expired && <span className="warning-chip">Expired {calendarDate(item.expires_at)}</span>}
          {!item.expired && item.due_for_review && <span className="warning-chip">Due for review</span>}
          {item.as_of && <span>As of {calendarDate(item.as_of)}</span>}
          {!item.due_for_review && item.review_by && <span>Review by {calendarDate(item.review_by)}</span>}
        </div>
        <h2>{item.statement}</h2><p>{item.rationale}</p>
        {(item.entities ?? []).length > 0 && <p className="entity-chips" aria-label="About">{(item.entities ?? []).map((chip) => <a key={chip.id ?? chip.name} className="entity-chip" href={`#/${window.location.hash.startsWith("#/demo/") ? "demo" : "console"}/people?record=${encodeURIComponent(chip.id ?? "")}`}>{chip.name}<small>{chip.kind}</small></a>)}</p>}
        <section className="knowledge-evidence" aria-label="Exact source evidence"><h3>Exact source evidence</h3><blockquote>{item.source_excerpt}</blockquote><a href={`#/${window.location.hash.startsWith("#/demo/") ? "demo" : "console"}/sources?record=${encodeURIComponent(item.source_id)}`}>Inspect original source and versions</a></section>
        {isCanonical ? (
          <details className="history-disclosure">
            <summary><Clock3 size={15} aria-hidden="true" /> Dates{item.last_reviewed_at ? ` · last confirmed ${shortDate(item.last_reviewed_at)}` : ""}</summary>
            <div className="dates-panel">
              <button className="secondary-button" type="button" disabled={dating} onClick={confirmStillTrue}><CheckCircle2 size={15} aria-hidden="true" /> Still true, review again in 90 days</button>
              <form className="revision-form" onSubmit={saveDates}>
                <div className="date-row">
                  <div className="form-field"><label htmlFor={`as-of-${item.id}`}>True as of</label><input id={`as-of-${item.id}`} type="date" value={dates.as_of} onChange={(event) => setDates({ ...dates, as_of: event.target.value })} /></div>
                  <div className="form-field"><label htmlFor={`review-by-${item.id}`}>Review by</label><input id={`review-by-${item.id}`} type="date" value={dates.review_by} onChange={(event) => setDates({ ...dates, review_by: event.target.value })} /></div>
                  <div className="form-field"><label htmlFor={`expires-${item.id}`}>Stop using after</label><input id={`expires-${item.id}`} type="date" value={dates.expires_at} onChange={(event) => setDates({ ...dates, expires_at: event.target.value })} /></div>
                </div>
                <button className="primary-button" type="submit" disabled={dating}>Save dates</button>
              </form>
            </div>
          </details>
        ) : (
          <details className="history-disclosure">
            <summary><Clock3 size={15} aria-hidden="true" /> Dates{item.last_reviewed_at ? ` · last confirmed ${shortDate(item.last_reviewed_at)}` : ""}</summary>
            <dl>
              <dt>True as of</dt><dd>{calendarDate(item.as_of) || "—"}</dd>
              <dt>Review by</dt><dd>{calendarDate(item.review_by) || "—"}</dd>
              <dt>Stop using after</dt><dd>{calendarDate(item.expires_at) || "—"}</dd>
              <dt>Last confirmed</dt><dd>{shortDate(item.last_reviewed_at) || "—"}</dd>
            </dl>
          </details>
        )}
        <details className="history-disclosure" onToggle={(event) => { if (event.currentTarget.open) void loadHistory(); }}>
          <summary><History size={15} aria-hidden="true" /> {item.revision_count} {item.revision_count === 1 ? "revision" : "revisions"} · {isCanonical ? "inspect or supersede" : "inspect history"}</summary>
          <div className="history-layout">
            <ol className="revision-list">
              {revisions.map((revision) => <li key={revision.id}><div><strong>Revision {revision.revision}</strong><time dateTime={revision.approved_at}>{timeAgo(revision.approved_at)}</time></div><p>{revision.statement}</p><small>{revision.change_note}</small><blockquote>{revision.source_excerpt}</blockquote><small>Source version: {revision.source_version_id ?? "Unknown"}</small></li>)}
            </ol>
            {isCanonical && (
              <form className="revision-form" onSubmit={supersede}>
                <div className="form-field"><label htmlFor={`revision-statement-${item.id}`}>New canonical wording</label><textarea id={`revision-statement-${item.id}`} value={statement} onChange={(event) => setStatement(event.target.value)} rows={3} minLength={3} required /></div>
                <div className="form-field"><label htmlFor={`revision-rationale-${item.id}`}>Rationale</label><textarea id={`revision-rationale-${item.id}`} value={rationale} onChange={(event) => setRationale(event.target.value)} rows={2} /></div>
                <div className="form-field"><label htmlFor={`revision-note-${item.id}`}>Revision note</label><input id={`revision-note-${item.id}`} value={changeNote} onChange={(event) => setChangeNote(event.target.value)} minLength={3} required placeholder="What changed, and why?" /></div>
                <button className="primary-button" type="submit" disabled={saving || (statement === item.statement && rationale === item.rationale)}>{saving ? "Saving…" : "Approve new revision"}</button>
              </form>
            )}
          </div>
        </details>
        <details className="history-disclosure" onToggle={(event) => { if (event.currentTarget.open) void loadRelations(); }}>
          <summary>Relations</summary>
          {relations.length ? <ol className="relation-list">{relations.map((edge) => <li key={edge.id}><strong>{relationLabel(edge)}</strong><p>{edge.other_statement}</p><small>{edge.other_status}</small></li>)}</ol> : <p>{relationsLoaded ? "No stored relations." : "Open to load relation history."}</p>}
        </details>
      </div>
      {attention && <span className="attention-icon"><TriangleAlert size={17} /></span>}
    </article>
  );
}

type SourceSort = "recent" | "versions" | "proposals" | "title";

const SOURCE_SORTS: Record<SourceSort, { label: string; compare: (a: Source, b: Source) => number }> = {
  recent: {
    label: "Newest",
    compare: (a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
  },
  versions: {
    label: "Most versions",
    compare: (a, b) =>
      b.current_version - a.current_version ||
      new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
  },
  proposals: {
    label: "Most proposals",
    compare: (a, b) =>
      b.proposal_count - a.proposal_count ||
      new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
  },
  title: { label: "A–Z", compare: (a, b) => a.title.localeCompare(b.title) },
};

const SOURCE_SORT_ORDER = Object.keys(SOURCE_SORTS) as SourceSort[];

export function SourcesView({ recordId, onSelect, sources, onChanged, onNotice, onError }: { recordId?: string; onSelect: (id: string | null) => void; sources: Source[]; onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void }) {
  const [kind, setKind] = useState<string>("all");
  const [query, setQuery] = useState("");
  const [sensitivity, setSensitivity] = useState("all");
  const selectedId = recordId;
  const selectedSource = selectedId ? sources.find(source => source.id === selectedId) : undefined;
  const [sort, setSort] = useState<SourceSort>("recent");

  const kinds = useMemo(() => {
    const counts = new Map<string, number>();
    sources.forEach((source) => counts.set(source.kind, (counts.get(source.kind) ?? 0) + 1));
    return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [sources]);

  const visible = useMemo(() => {
    const rows = sources.filter(source => (kind === "all" || source.kind === kind) && (sensitivity === "all" || source.sensitivity === sensitivity) && `${source.title} ${source.content}`.toLowerCase().includes(query.toLowerCase()));
    return [...rows].sort(SOURCE_SORTS[sort].compare);
  }, [sources, kind, sensitivity, query, sort]);

  return (
    <section className="ob-library">
      {sources.length === 0 ? <section className="panel-card"><EmptyState icon={<Archive />} title="No sources yet">Capture a project note, interview, decision, or piece of research.</EmptyState></section> : (
        <>
          <ListToolbar label="Search sources" placeholder="Search sources" query={query} onQuery={setQuery}
            choices={[kind !== "all" ? kind : "", sensitivity !== "all" ? sensitivity : "", sort !== "recent" ? SOURCE_SORTS[sort].label : ""].filter(Boolean)}
            onReset={() => { setKind("all"); setSensitivity("all"); setSort("recent"); }}>
            <select aria-label="Filter sources by kind" value={kind} onChange={event => setKind(event.target.value)}>
              <option value="all">All kinds</option>
              {kinds.map(([name, count]) => <option key={name} value={name}>{name} ({count})</option>)}
            </select>
            <select aria-label="Filter source visibility" value={sensitivity} onChange={event => setSensitivity(event.target.value)}><option value="all">All visibility</option><option value="private">Private</option><option value="internal">Internal</option><option value="public">Public</option></select>
            <select aria-label="Sort sources" value={sort} onChange={e => setSort(e.target.value as SourceSort)}>
              {SOURCE_SORT_ORDER.map(key => <option key={key} value={key}>Sort: {SOURCE_SORTS[key].label}</option>)}
            </select>
          </ListToolbar>
          <div className="ob-result-count" role="status">{visible.length} of {sources.length} {sources.length === 1 ? "source" : "sources"}</div>
          <div className="source-grid source-table">
            <div className="source-table-head"><span>Source</span><span>Type</span><span>Visibility</span><span>Version</span></div>
            {visible.map((source) => <button className="source-table-row" aria-current={selectedId === source.id || undefined} key={source.id} onClick={() => onSelect(source.id)}><strong>{source.title}</strong><span>{source.kind}</span><span>{source.sensitivity}</span><span>v{source.current_version}</span><ChevronRight size={16}/></button>)}
            {visible.length === 0 && <EmptyState icon={<Archive />} title="No matching sources">Try another search or change your filters.</EmptyState>}
          </div>
        </>
      )}
      {selectedId && (
        <Detail key={selectedId} title={selectedSource ? "Source and versions" : "Source unavailable"} onClose={() => onSelect(null)}>
          {selectedSource
            ? <SourceCard source={selectedSource} onChanged={onChanged} onNotice={onNotice} onError={onError} />
            : <p>This source is not available in the current workspace. It may have been removed or you may not have access.</p>}
        </Detail>
      )}
    </section>
  );
}

function SourceCard({ source, onChanged, onNotice, onError }: { source: Source; onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void }) {
  const client = useBrainClient();
  const [content, setContent] = useState(source.content);
  const [changeNote, setChangeNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [versions, setVersions] = useState<SourceVersion[]>([]);
  const [versionsLoading, setVersionsLoading] = useState(false);

  async function loadVersions() {
    if (versions.length || versionsLoading) return;
    setVersionsLoading(true);
    try { setVersions(await client.sourceVersions(source.id)); }
    catch (requestError) { onError(requestError instanceof Error ? requestError.message : "Could not load source versions."); }
    finally { setVersionsLoading(false); }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    try {
      await client.addSourceVersion(source.id, content, changeNote);
      onNotice("Immutable source version created and new proposals added for review.");
      setChangeNote("");
      setVersions([]);
      await onChanged();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Could not add source version.");
    } finally { setSaving(false); }
  }

  return (
    <article className="source-card">
      <header><span className="source-icon"><FileText size={18} /></span><div className="source-meta"><span>{source.kind}</span><span>·</span><span>{source.sensitivity}</span></div><span className="version-chip">v{source.current_version}</span></header>
      <h2>{source.title}</h2><p>{source.content}</p>
      <div className="source-integrity"><span><Fingerprint size={14} /><code>{source.content_hash.slice(0, 12)}</code></span><span>Content hash</span></div>
      <footer><span>{source.proposal_count} proposals</span><time dateTime={source.created_at}>{timeAgo(source.created_at)}</time></footer>
      <details className="version-disclosure" onToggle={event => { if (event.currentTarget.open) void loadVersions(); }}><summary><History size={14}/> Version history</summary>{versionsLoading ? <p>Loading versions…</p> : <ol className="source-version-list">{versions.map(version => <li key={version.id}><strong>Version {version.version}</strong><span>{version.change_note || "Original"}</span><details><summary>Inspect original</summary><p>{version.content}</p><code>{version.content_hash}</code></details></li>)}</ol>}</details>
      <details className="version-disclosure">
        <summary><Plus size={14} /> Add immutable version</summary>
        <p>Each change creates a hashed version. Approved knowledge keeps pointing to the exact evidence it came from.</p>
        <form onSubmit={submit}>
          <div className="form-field"><label htmlFor={`version-content-${source.id}`}>Revised source content</label><textarea id={`version-content-${source.id}`} value={content} onChange={(event) => setContent(event.target.value)} rows={6} minLength={20} required /></div>
          <div className="form-field"><label htmlFor={`change-note-${source.id}`}>What changed?</label><input id={`change-note-${source.id}`} value={changeNote} onChange={(event) => setChangeNote(event.target.value)} minLength={3} required aria-describedby={`change-help-${source.id}`} /><span className="field-help" id={`change-help-${source.id}`}>The current version remains immutable.</span></div>
          <button className="primary-button" type="submit" disabled={saving || content === source.content}>{saving ? "Creating…" : "Create next version"}</button>
        </form>
      </details>
    </article>
  );
}

export function AskView({ initialQuestion, onSeedConsumed, onAssigned }: {
  initialQuestion?: string;
  onSeedConsumed?: () => void;
  onAssigned?: (id: string) => void;
}) {
  const client = useBrainClient();
  const [question, setQuestion] = useState(initialQuestion ?? "What do we believe makes AI-generated output valuable?");
  const [result, setResult] = useState<ChatResult | null>(null);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState("");
  const [asked, setAsked] = useState("");
  const [saved, setSaved] = useState("");
  const [evalVersion, setEvalVersion] = useState(0);
  const [askCount, setAskCount] = useState(0);
  const [savingTest, setSavingTest] = useState(false);
  const answerText = useRef<HTMLParagraphElement>(null);
  const citationButtons = useRef(new Map<number, HTMLButtonElement>());
  const seeded = useRef(false);
  const suggestions = ["What position do we hold most strongly?", "Which lessons are supported by evidence?", "What has changed recently?"];

  const runQuestion = useCallback(async (nextQuestion: string) => {
    citationButtons.current.clear();
    setResult(null);
    setAsking(true); setError(""); setSaved("");
    try { setResult(await client.chat(nextQuestion)); setAsked(nextQuestion); setAskCount((value) => value + 1); }
    catch (requestError) { setError(requestError instanceof Error ? requestError.message : "The question failed."); }
    finally { setAsking(false); }
  }, [client]);

  useEffect(() => {
    if (!initialQuestion || seeded.current) return;
    seeded.current = true;
    setQuestion(initialQuestion);
    onSeedConsumed?.();
    void runQuestion(initialQuestion);
  }, [initialQuestion, onSeedConsumed, runQuestion]);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (asking || savingTest) return;
    void runQuestion(question);
  }

  async function saveAsTest() {
    if (!result || savingTest) return;
    setSavingTest(true);
    setError("");
    try {
      await client.addEvalQuestion(result.grounded ? { question: asked, expected_ids: result.citations.map((citation) => citation.knowledge_id) } : { question: asked, expect_abstain: true });
      setSaved(result.grounded ? "Saved. A future run passes if the answer cites one of these items." : "Saved as a question the Brain should not answer.");
      setEvalVersion((value) => value + 1);
    } catch (requestError) { setError(requestError instanceof Error ? requestError.message : "Could not save the question."); }
    finally { setSavingTest(false); }
  }
  const citationNumber = (knowledgeId: string) => (result?.citations.findIndex((citation) => citation.knowledge_id === knowledgeId) ?? -1) + 1;

  function openCitation(number: number, trigger: HTMLButtonElement) {
    const evidence = document.getElementById(`answer-source-${number}`);
    if (!(evidence instanceof HTMLDetailsElement)) return;
    citationButtons.current.set(number, trigger);
    evidence.open = true;
    evidence.querySelector("summary")?.focus({ preventScroll: true });
    evidence.scrollIntoView?.({ block: "center" });
  }

  function citationButton(number: number) {
    if (!number) return null;
    return <button type="button" aria-controls={`answer-source-${number}`} aria-label={`Show evidence ${number}`}
      onClick={e => openCitation(number, e.currentTarget)}>[{number}]</button>;
  }

  return (
    <div className="ask-workspace">
      <section className="ask-composer panel-card">
        <form action="/api/v1/chat" method="post" onSubmit={submit}>
          <label className="sr-only" htmlFor="question">Question</label>
          <textarea id="question" name="question" value={question} onChange={(event) => setQuestion(event.target.value)} rows={3} required minLength={3} placeholder="Ask about an approved position, lesson, or decision…" />
          <div className="ask-actions">
            <span><ShieldCheck size={16} /> Approved knowledge only</span>
            <div className="run-actions">
              {onAssigned && <AssignGoal question={question} onAssigned={onAssigned} disabled={asking || savingTest} />}
              <button className="primary-button" type="submit" disabled={asking || savingTest}>{asking ? "Searching…" : "Ask the Brain"}<ArrowRight size={17} /></button>
            </div>
          </div>
        </form>
      </section>
      {asking && <div role="status" className="ob-pending">Checking approved knowledge for evidence…</div>}
      {error && <div className="alert alert--error" role="alert">{error}</div>}
      {result && (
        <section className="answer-card panel-card" aria-label="Answer">
          <p className="ob-asked">Asked: {asked}</p>
          <header><span className={result.grounded ? "grounded-badge" : "ungrounded-badge"}>{result.grounded ? <ShieldCheck size={15} /> : <CircleDot size={15} />}{result.grounded ? "Grounded answer" : "Not enough approved knowledge"}</span></header>
          <p className="answer-text" ref={answerText} tabIndex={-1}>
            {result.written && result.sentences?.length ? result.sentences.map((sentence, index) => (
              <span key={index}>{sentence.text}{sentence.knowledge_ids.map(knowledgeId => (
                <sup key={knowledgeId} className="answer-cite">{citationButton(citationNumber(knowledgeId))}</sup>
              ))}{" "}</span>
            )) : <>
              {result.answer}
              {result.grounded && result.citations.length > 0 && <span className="answer-cite ob-answer-sources">
                Evidence {result.citations.map((citation, i) => <span key={`${citation.knowledge_id}-${i}`}>{citationButton(i+1)}</span>)}
              </span>}
            </>}
          </p>
          {result.written && <p className="section-sub answer-note">Written by the model from the approved items below. Each sentence was checked against the items it cites{result.dropped_sentences ? `; ${result.dropped_sentences} that could not be traced ${result.dropped_sentences === 1 ? "was" : "were"} left out` : ""}.</p>}
          <div className="answer-save"><button className="secondary-button" type="button" onClick={saveAsTest} disabled={!asked || !!saved || savingTest}>{savingTest ? "Saving…" : "Save as test question"}</button>{saved && <span role="status">{saved}</span>}</div>
          {!result.grounded && (result.near_matches?.length ?? 0) > 0 && <div className="citations near-matches"><h2>Close, but not an answer</h2><p className="section-sub">These approved items share words with your question. Check them before relying on them.</p>{result.near_matches!.map((citation, index) => <EvidenceCitation key={`near-${citation.knowledge_id}-${index}`} index={index+1} title={citation.source_title} excerpt={citation.excerpt} knowledgeId={citation.knowledge_id} href={`#/${window.location.hash.startsWith("#/demo/") ? "demo" : "console"}/sources?record=${encodeURIComponent(citation.source_id)}`}/>)}</div>}
          {result.citations.length > 0 && <div className="citations"><h2>Evidence used</h2>{result.citations.map((citation, index) => (
            <EvidenceCitation key={`${citation.knowledge_id}-${index}`} index={index+1} id={`answer-source-${index+1}`}
              onReturn={() => (citationButtons.current.get(index + 1) ?? answerText.current)?.focus()}
              title={citation.source_title} excerpt={citation.excerpt} knowledgeId={citation.knowledge_id}
              href={`#/${window.location.hash.startsWith("#/demo/") ? "demo" : "console"}/sources?record=${encodeURIComponent(citation.source_id)}`}/>
          ))}</div>}
        </section>
      )}
      <div className="suggestion-row"><span>Try asking</span>{suggestions.map(suggestion => (
        <button key={suggestion} onClick={() => { setQuestion(suggestion); document.getElementById("question")?.focus(); }}>{suggestion}</button>
      ))}</div>
      <UnansweredPanel version={askCount} />
      <EvalPanel version={evalVersion} />
    </div>
  );
}

export function StudioView({
  interviews, drafts, knowledge, onChanged, onNotice, onError,
}: {
  interviews: InterviewSession[]; drafts: Draft[]; knowledge: Knowledge[];
  onChanged: () => Promise<void>; onNotice: (v: string) => void; onError: (v: string) => void;
}) {
  const [tab, setTab] = useState<"interviews" | "drafts">("interviews");
  const [showNewInterview, setShowNewInterview] = useState(false);
  const [showAssemble, setShowAssemble] = useState(false);
  const [selectedInterview, setSelectedInterview] = useState<string | null>(null);
  const [selectedDraft, setSelectedDraft] = useState<string | null>(null);

  if (selectedInterview) {
    return <InterviewDetailView sessionId={selectedInterview} onBack={() => setSelectedInterview(null)} onChanged={onChanged} onNotice={onNotice} onError={onError} />;
  }
  if (selectedDraft) {
    return <DraftDetailView draftId={selectedDraft} onBack={() => setSelectedDraft(null)} onNotice={onNotice} onError={onError} />;
  }

  return (
    <div className="studio-layout">
      <PanelTabs label="Studio" value={tab} onChange={setTab} options={[
        { value: "interviews", label: <><Mic2 size={16} /> Interviews {interviews.length}</> },
        { value: "drafts", label: <><FileText size={16} /> Drafts {drafts.length}</> },
      ]}>

      <TabPanel value="interviews">
        <section className="ob-studio-list">
          <div className="card-heading">
            <div><h2>Interviews</h2><p className="section-sub">Responses become source material for review.</p></div>
            <button className="primary-button btn--pill" onClick={() => setShowNewInterview(true)}><Plus size={17} /> New interview</button>
          </div>
          {interviews.length === 0 ? (
            <EmptyState icon={<Mic2 />} title="No interviews yet">Create an interview to capture expert knowledge through a guided conversation.</EmptyState>
          ) : (
            <div className="studio-grid">
              {interviews.map((s) => (
                <article key={s.id} className="panel-card studio-card" role="button" tabIndex={0} onKeyDown={e=>{if(e.key === "Enter" || e.key === " "){e.preventDefault();setSelectedInterview(s.id);}}} onClick={() => setSelectedInterview(s.id)}>
                  <header><span className={`status-chip status-chip--${s.status}`}>{s.status}</span><span>{s.question_count} question{s.question_count === 1 ? "" : "s"}</span></header>
                  <h3>{s.title}</h3>
                  {s.person && <p className="studio-meta">{s.person}{s.topic && ` · ${s.topic}`}</p>}
                  <footer>
                    <span>{s.response_count} response{s.response_count === 1 ? "" : "s"}</span>
                    {s.extracted_count > 0 && <span>{s.extracted_count} extracted</span>}
                    <time>{timeAgo(s.created_at)}</time>
                  </footer>
                </article>
              ))}
            </div>
          )}
        </section>
      </TabPanel>
      <TabPanel value="drafts">
        <section className="ob-studio-list">
          <div className="card-heading">
            <div><h2>Drafts</h2><p className="section-sub">Build from approved knowledge with citations.</p></div>
            <button className="primary-button btn--pill" onClick={() => setShowAssemble(true)}><Sparkles size={17} /> Assemble draft</button>
          </div>
          {drafts.length === 0 ? (
            <EmptyState icon={<FileText />} title="No drafts yet">Assemble a draft from approved knowledge to create articles, briefs, or agent context.</EmptyState>
          ) : (
            <div className="studio-grid">
              {drafts.map((d) => (
                <article key={d.id} className="panel-card studio-card" role="button" tabIndex={0} onKeyDown={e=>{if(e.key === "Enter" || e.key === " "){e.preventDefault();setSelectedDraft(d.id);}}} onClick={() => setSelectedDraft(d.id)}>
                  <header><span className="type-chip">{d.intent}</span><span>{d.section_count} sections</span></header>
                  <h3>{d.title}</h3>
                  {d.audience && <p className="studio-meta">For: {d.audience}</p>}
                  <footer>
                    <span>{d.citation_count} citations</span>
                    <time>{timeAgo(d.updated_at)}</time>
                  </footer>
                </article>
              ))}
            </div>
          )}
        </section>
      </TabPanel>
      </PanelTabs>
      {showNewInterview && <NewInterviewDialog onClose={() => setShowNewInterview(false)} onCreated={async () => { setShowNewInterview(false); await onChanged(); }} onError={onError} />}
      {showAssemble && <AssembleDraftDialog knowledge={knowledge} onClose={() => setShowAssemble(false)} onCreated={async () => { setShowAssemble(false); await onChanged(); }} onError={onError} />}
    </div>
  );
}

function NewInterviewDialog({ onClose, onCreated, onError }: { onClose: () => void; onCreated: () => Promise<void>; onError: (v: string) => void }) {
  const client = useBrainClient();
  const [saving, setSaving] = useState(false);
  const dialogRef = useModalDialog();

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault(); setSaving(true);
    const data = new FormData(e.currentTarget);
    try {
      await client.createInterview({
        title: String(data.get("title")),
        topic: String(data.get("topic") || ""),
        person: String(data.get("person") || ""),
        audience: String(data.get("audience") || ""),
      });
      await onCreated();
    } catch (err) { onError(err instanceof Error ? err.message : "Failed to create interview"); setSaving(false); }
  }

  return (
    <dialog ref={dialogRef} className="capture-dialog" aria-labelledby="interview-heading" onCancel={(e) => { e.preventDefault(); onClose(); }}>
      <header><div><span className="eyebrow">New interview</span><h1 id="interview-heading">Start a guided conversation</h1></div><button className="ghost-icon" aria-label="Close dialog" onClick={onClose}><X size={20} /></button></header>
      <form onSubmit={submit}>
        <div className="form-field"><label htmlFor="int-title">Title</label><input id="int-title" name="title" required minLength={3} maxLength={240} autoFocus placeholder="e.g. Founder interview, product vision" /></div>
        <div className="form-field"><label htmlFor="int-topic">Topic</label><input id="int-topic" name="topic" maxLength={2000} placeholder="What area to explore" /></div>
        <div className="form-row">
          <div className="form-field"><label htmlFor="int-person">Person</label><input id="int-person" name="person" maxLength={160} placeholder="Who is being interviewed" /></div>
          <div className="form-field"><label htmlFor="int-audience">Audience</label><input id="int-audience" name="audience" maxLength={160} placeholder="Who will read the output" /></div>
        </div>
        <footer><button className="secondary-button" type="button" onClick={onClose}>Cancel</button><button className="primary-button" type="submit" disabled={saving}>{saving ? "Creating…" : "Create interview"}</button></footer>
      </form>
    </dialog>
  );
}

function InterviewDetailView({ sessionId, onBack, onChanged, onNotice, onError }: { sessionId: string; onBack: () => void; onChanged: () => Promise<void>; onNotice: (v: string) => void; onError: (v: string) => void }) {
  const client = useBrainClient();
  const [session, setSession] = useState<InterviewSessionDetail | null>(null);
  const [newQuestion, setNewQuestion] = useState("");
  const [responding, setResponding] = useState<string | null>(null);
  const [responseText, setResponseText] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try { setSession(await client.interview(sessionId)); }
    catch (err) { onError(err instanceof Error ? err.message : "Failed to load interview"); }
  }, [client, sessionId, onError]);
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { void load(); }, [load]);

  async function addQ() {
    if (!newQuestion.trim() || !session) return;
    setBusy(true);
    try {
      await client.addQuestion(session.id, newQuestion.trim());
      setNewQuestion("");
      await load();
    } catch (err) { onError(err instanceof Error ? err.message : "Failed to add question"); }
    finally { setBusy(false); }
  }

  async function submitR() {
    if (!responseText.trim() || !responding || !session) return;
    setBusy(true);
    try {
      await client.submitResponse(session.id, responding, responseText.trim());
      setResponding(null); setResponseText("");
      await load();
    } catch (err) { onError(err instanceof Error ? err.message : "Failed to submit response"); }
    finally { setBusy(false); }
  }

  async function complete() {
    if (!session) return;
    setBusy(true);
    try {
      await client.completeInterview(session.id);
      onNotice("Interview completed. Proposals added to review queue.");
      await onChanged();
      onBack();
    } catch (err) { onError(err instanceof Error ? err.message : "Failed to complete interview"); }
    finally { setBusy(false); }
  }

  if (!session) return <div className="panel-card"><EmptyState icon={<Clock3 />} title="Loading…">Fetching interview details.</EmptyState></div>;

  return (
    <div className="studio-detail">
      <button className="text-button" onClick={onBack}><ArrowRight size={15} style={{ transform: "rotate(180deg)" }} /> Back to interviews</button>
      <section className="panel-card">
        <div className="card-heading">
          <div><span className={`status-chip status-chip--${session.status}`}>{session.status}</span><h2>{session.title}</h2>{session.person && <p className="studio-meta">{session.person}{session.topic && ` · ${session.topic}`}</p>}</div>
        </div>
        <div className="interview-questions">
          {session.questions.map((q) => (
            <div key={q.id} className="interview-q">
              <div className="interview-q-label"><strong>Q{q.ordinal}:</strong> {q.question_text}</div>
              {q.response_text ? (
                <div className="interview-a"><strong>A:</strong> {q.response_text}{q.extracted && <span className="type-chip" style={{ marginLeft: 8 }}>extracted</span>}</div>
              ) : (
                <div className="interview-a interview-a--empty">
                  {responding === q.id ? (
                    <div className="respond-form">
                      <textarea value={responseText} onChange={(e) => setResponseText(e.target.value)} rows={3} placeholder="Type the response…" autoFocus />
                      <div><button className="primary-button" onClick={submitR} disabled={busy || !responseText.trim()}>Save response</button><button className="secondary-button" onClick={() => { setResponding(null); setResponseText(""); }}>Cancel</button></div>
                    </div>
                  ) : (
                    <button className="secondary-button" onClick={() => setResponding(q.id)} disabled={session.status === "completed"}>Respond</button>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
        {session.status !== "completed" && (
          <div className="interview-add">
            <input value={newQuestion} onChange={(e) => setNewQuestion(e.target.value)} aria-label="Follow-up question" placeholder="Add a follow-up question…" onKeyDown={(e) => { if (e.key === "Enter" && !busy) void addQ(); }} />
            <button className="secondary-button" onClick={addQ} disabled={busy || !newQuestion.trim()}><Plus size={15} /> Add</button>
          </div>
        )}
        {session.status !== "completed" && session.questions.some((q) => q.response_text.trim()) && (
          <div className="interview-complete">
            <button className="primary-button" onClick={complete} disabled={busy}><Check size={17} /> {busy ? "Completing…" : "Complete & extract proposals"}</button>
            <p>All responses will become source material. Proposals enter the normal review queue.</p>
          </div>
        )}
      </section>
    </div>
  );
}

function AssembleDraftDialog({ knowledge, onClose, onCreated, onError }: { knowledge: Knowledge[]; onClose: () => void; onCreated: () => Promise<void>; onError: (v: string) => void }) {
  const client = useBrainClient();
  const [selected, setSelected] = useState<string[]>(knowledge.filter((k) => !k.stale).map((k) => k.id));
  const [title, setTitle] = useState("");
  const [intent, setIntent] = useState("brief");
  const [audience, setAudience] = useState("");
  const [busy, setBusy] = useState(false);
  const dialogRef = useModalDialog();

  function toggle(id: string) { setSelected((p) => p.includes(id) ? p.filter((x) => x !== id) : [...p, id]); }

  async function submit() {
    if (!title.trim() || selected.length === 0) return;
    setBusy(true);
    try {
      await client.assembleDraft({ title: title.trim(), intent, audience, knowledge_ids: selected, include_excerpts: true });
      await onCreated();
    } catch (err) { onError(err instanceof Error ? err.message : "Failed to assemble draft"); setBusy(false); }
  }

  const usable = knowledge.filter((k) => !k.stale);

  return (
    <dialog ref={dialogRef} className="capture-dialog" aria-labelledby="draft-heading" onCancel={(e) => { e.preventDefault(); onClose(); }}>
      <header><div><span className="eyebrow">Assemble draft</span><h1 id="draft-heading">Build from approved knowledge</h1></div><button className="ghost-icon" aria-label="Close dialog" onClick={onClose}><X size={20} /></button></header>
      <div className="form-field"><label htmlFor="draft-title">Title</label><input id="draft-title" value={title} onChange={(e) => setTitle(e.target.value)} required minLength={3} maxLength={240} autoFocus placeholder="e.g. Q4 investor brief" /></div>
      <div className="form-row">
        <div className="form-field"><label htmlFor="draft-intent">Intent</label><select id="draft-intent" value={intent} onChange={(e) => setIntent(e.target.value)}><option value="brief">Brief</option><option value="article">Article</option><option value="agent">Agent context</option><option value="questions">Questions</option></select></div>
        <div className="form-field"><label htmlFor="draft-audience">Audience</label><input id="draft-audience" value={audience} onChange={(e) => setAudience(e.target.value)} maxLength={160} placeholder="e.g. Enterprise leaders" /></div>
      </div>
      <div className="form-field"><label>Knowledge atoms ({selected.length} of {usable.length} selected)</label>
        <ul className="evidence-list" style={{ maxHeight: 200, overflow: "auto" }}>
          {usable.map((k) => (
            <li key={k.id}><button type="button" className={selected.includes(k.id) ? "evidence-row" : "evidence-row is-off"} onClick={() => toggle(k.id)}>
              <span className="evidence-box">{selected.includes(k.id) && <Check size={12} />}</span>
              <span className="evidence-copy"><strong>{k.statement}</strong><small><span className="type-chip">{k.type}</span> v{k.version}</small></span>
            </button></li>
          ))}
        </ul>
      </div>
      <footer><button className="secondary-button" onClick={onClose}>Cancel</button><button className="primary-button" onClick={submit} disabled={busy || !title.trim() || selected.length === 0}>{busy ? "Assembling…" : `Assemble ${selected.length} atoms`}</button></footer>
    </dialog>
  );
}

function DraftDetailView({ draftId, onBack, onNotice, onError }: { draftId: string; onBack: () => void; onNotice: (v: string) => void; onError: (v: string) => void }) {
  const client = useBrainClient();
  const [draft, setDraft] = useState<DraftDetail | null>(null);

  const load = useCallback(async () => {
    try { setDraft(await client.draft(draftId)); }
    catch (err) { onError(err instanceof Error ? err.message : "Failed to load draft"); }
  }, [client, draftId, onError]);
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { void load(); }, [load]);

  async function downloadMarkdown() {
    if (!draft) return;
    const lines = [`# ${draft.title}`, `Audience: ${draft.audience || "not specified"}`, `Intent: ${draft.intent}`, ""];
    for (const section of draft.sections) {
      if (section.title) lines.push(`## ${section.title}`);
      lines.push(section.content, "");
      if (section.knowledge_items.length > 0) {
        lines.push("**Sources:**");
        for (const k of section.knowledge_items) {
          lines.push(`- [${k.type}] ${k.statement}`);
        }
        lines.push("");
      }
    }
    const blob = new Blob([lines.join("\n")], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a"); a.href = url; a.download = `draft-${draft.title.toLowerCase().replace(/\s+/g, "-")}.md`; a.click();
    URL.revokeObjectURL(url);
    onNotice("Draft downloaded as markdown.");
  }

  if (!draft) return <div className="panel-card"><EmptyState icon={<Clock3 />} title="Loading…">Fetching draft.</EmptyState></div>;

  return (
    <div className="studio-detail">
      <button className="text-button" onClick={onBack}><ArrowRight size={15} style={{ transform: "rotate(180deg)" }} /> Back to drafts</button>
      <section className="panel-card">
        <div className="card-heading">
          <div><span className="type-chip">{draft.intent}</span><h2>{draft.title}</h2>{draft.audience && <p className="studio-meta">For: {draft.audience}</p>}</div>
          <div><button className="secondary-button" onClick={downloadMarkdown}><Download size={16} /> Markdown</button></div>
        </div>
        {draft.sections.map((section) => (
          <div key={section.id} className="draft-section">
            {section.title && <h3>{section.title}</h3>}
            <div className="draft-content">{section.content}</div>
            {section.knowledge_items.length > 0 && (
              <div className="draft-citations"><strong>Cited knowledge:</strong>
                <ul>{section.knowledge_items.map((k) => <li key={k.id}><span className="type-chip">{k.type}</span> {k.statement}</li>)}</ul>
              </div>
            )}
          </div>
        ))}
        {draft.sections.length === 0 && <EmptyState icon={<FileText />} title="Empty draft">This draft has no sections yet.</EmptyState>}
      </section>
    </div>
  );
}

const PACK_INTENTS = [
  { id: "brief", label: "Draft brief", note: "Argument outline with every claim mapped to a source" },
  { id: "article", label: "Point-of-view article", note: "Long-form narrative built from approved positions" },
  { id: "agent", label: "Agent context", note: "Scoped package for Codex, Claude, Hermes or Grok" },
  { id: "questions", label: "Interview questions", note: "Follow-ups grounded in what is already known" },
] as const;

type PackIntentId = (typeof PACK_INTENTS)[number]["id"];

type Pack = { text: string; atoms: number; sources: number; tokens: number };

function buildPack(intent: PackIntentId, audience: string, cited: boolean, atoms: Knowledge[]): Pack {
  const meta = PACK_INTENTS.find((option) => option.id === intent) ?? PACK_INTENTS[0];
  const sourceCount = new Set(atoms.map((item) => item.source_title)).size;
  const lines = [
    `# Context pack: ${meta.label}`,
    `Audience: ${audience.trim() || "not specified"}`,
    `Scope: ${atoms.length} approved ${atoms.length === 1 ? "atom" : "atoms"} from ${sourceCount} ${sourceCount === 1 ? "source" : "sources"}`,
    `Evidence policy: ${cited ? "canonical statement + source excerpt" : "canonical statement only"}`,
    "",
    "## Canonical knowledge",
    "",
  ];
  atoms.forEach((item, index) => {
    lines.push(`[K${index + 1}] ${item.statement}`);
    lines.push(`      type: ${item.type} · source: "${item.source_title}" · v${item.version}`);
    if (cited && item.source_excerpt.trim()) {
      lines.push(`      evidence: "${item.source_excerpt.trim().replace(/\s+/g, " ")}"`);
    }
    lines.push("");
  });
  const text = lines.join("\n");
  return { text, atoms: atoms.length, sources: sourceCount, tokens: Math.ceil(text.length / 4) };
}

export function ActivateView({ knowledge, onNavigate, onNotice }: {
  knowledge: Knowledge[];
  onNavigate: (view: View) => void;
  onNotice: (message: string) => void;
}) {
  const [intent, setIntent] = useState<PackIntentId>("brief");
  const [audience, setAudience] = useState("Enterprise technology leaders");
  const [cited, setCited] = useState(true);
  const [query, setQuery] = useState("");
  const [excluded, setExcluded] = useState<string[]>([]);
  const [copying, setCopying] = useState(false);
  const [copyResult, setCopyResult] = useState<{ text: string; ok: boolean }>();

  const usable = useMemo(() => knowledge.filter((item) => !item.stale), [knowledge]);
  const included = useMemo(() => usable.filter((item) => !excluded.includes(item.id)), [usable, excluded]);
  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return usable;
    return usable.filter((item) =>
      `${item.statement} ${item.source_title} ${item.type}`.toLowerCase().includes(needle));
  }, [usable, query]);
  const pack = useMemo(() => buildPack(intent, audience, cited, included), [intent, audience, cited, included]);
  const heldBack = knowledge.length - usable.length;

  function toggle(id: string) {
    setExcluded((previous) => (previous.includes(id) ? previous.filter((value) => value !== id) : [...previous, id]));
  }

  async function copyPack() {
    setCopying(true);
    setCopyResult(undefined);
    try {
      await navigator.clipboard.writeText(pack.text);
      setCopyResult({ text: pack.text, ok: true });
    } catch {
      setCopyResult({ text: pack.text, ok: false });
    } finally {
      setCopying(false);
    }
  }

  function downloadPack() {
    const blob = new Blob([pack.text], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `context-pack-${intent}.md`;
    link.click();
    URL.revokeObjectURL(url);
    onNotice("Context pack downloaded as markdown.");
  }

  return (
    <div className="activate-layout">
      <section className="composer-card panel-card">
        <header className="composer-head">
          <h2>Choose an outcome</h2>
          <p className="composer-sub">Select approved knowledge to include. No text is generated.</p>
        </header>

        {knowledge.length === 0 ? (
          <div className="activate-empty">
            <span className="preview-hero-icon"><Layers3 size={24} /></span>
            <h3>No approved knowledge yet</h3>
            <p>A context pack can only draw on approved atoms. Capture a source, review the proposals it produces, and approve the ones worth keeping. Then come back and assemble the pack.</p>
            <div className="hero-actions">
              <button className="primary-button btn--pill" onClick={() => onNavigate("sources")}><Plus size={17} /> Capture a source</button>
              <button className="secondary-button btn--pill" onClick={() => onNavigate("inbox")}><Inbox size={17} /> Open the review inbox</button>
            </div>
          </div>
        ) : null}

        <div className="intent-grid" role="radiogroup" aria-label="Output intent">
          {PACK_INTENTS.map((option) => (
            <label key={option.id} className={intent === option.id ? "intent-card is-on" : "intent-card"}>
              <input type="radio" name="pack-intent" className="sr-only" checked={intent === option.id} onChange={() => setIntent(option.id)} />
              <strong>{option.label}</strong>
              <small>{option.note}</small>
              <span className="intent-mark" aria-hidden="true">{intent === option.id && <Check size={13} />}</span>
            </label>
          ))}
        </div>

        <div className="composer-fields">
          <div className="form-field">
            <label htmlFor="pack-audience">Who is this for?</label>
            <input id="pack-audience" className="input" value={audience} maxLength={120}
              onChange={(event) => setAudience(event.target.value)} placeholder="e.g. Series A investors" />
          </div>
          <div className="form-field">
            <label>Evidence policy</label>
            <div className="policy-row" role="radiogroup" aria-label="Evidence policy">
              <label className={cited ? "policy-chip is-on" : "policy-chip"}>
                <input type="radio" className="sr-only" name="pack-policy" checked={cited} onChange={() => setCited(true)} />Canonical + excerpt
              </label>
              <label className={cited ? "policy-chip" : "policy-chip is-on"}>
                <input type="radio" className="sr-only" name="pack-policy" checked={!cited} onChange={() => setCited(false)} />Canonical only
              </label>
            </div>
            <span className="field-help">{cited ? "Every claim carries the exact source excerpt it came from." : "Quotes are dropped. Claims keep their source title and version."}</span>
          </div>
        </div>

        <div className="evidence-block">
          <div className="evidence-toolbar">
            <div className="search-field">
              <Search size={17} aria-hidden="true" />
              <input type="search" value={query} placeholder="Filter approved atoms…"
                aria-label="Filter approved knowledge" onChange={(event) => setQuery(event.target.value)} />
            </div>
            <span className="evidence-count"><strong>{included.length}</strong> of {usable.length} included{heldBack > 0 ? ` · ${heldBack} stale held back` : ""}</span>
          </div>
          <ul className="evidence-list">
            {matches.map((item) => {
              const on = !excluded.includes(item.id);
              return (
                <li key={item.id}>
                  <button type="button" className={on ? "evidence-row" : "evidence-row is-off"} aria-pressed={on} onClick={() => toggle(item.id)}>
                    <span className="evidence-box" aria-hidden="true">{on && <Check size={12} />}</span>
                    <span className="evidence-copy">
                      <strong title={plainText(item.statement)}>{plainText(item.statement)}</strong>
                      <small><span className="type-chip">{item.type}</span> v{item.version} · {item.source_title}</small>
                    </span>
                  </button>
                </li>
              );
            })}
            {matches.length === 0 ? <li className="evidence-empty">No approved atom matches that filter.</li> : null}
          </ul>
        </div>
      </section>

      <aside className="activate-rail">
        <div className="pack-panel panel-card">
          <div className="context-pack-header">
            <span><Layers3 size={19} /> Context pack</span>
            <span className="pack-chip">{PACK_INTENTS.find((option) => option.id === intent)?.label}</span>
          </div>
          <div className="pack-stats">
            <div><strong>{pack.atoms}</strong><span>atoms</span></div>
            <div><strong>{pack.sources}</strong><span>sources</span></div>
            <div><strong>≈{pack.tokens.toLocaleString()}</strong><span>tokens</span></div>
          </div>
          <pre className="context-lines" tabIndex={0} role="region" aria-label="Context pack preview">{pack.text}</pre>
          <div className="pack-actions">
            <button className="primary-button" onClick={copyPack} disabled={copying}><Copy size={16} /> {copying ? "Copying…" : "Copy pack"}</button>
            <button className="secondary-button" onClick={downloadPack}><Download size={16} /> Markdown</button>
          </div>
          {copyResult?.text === pack.text && (copyResult.ok
            ? <p role="status">Context pack copied to the clipboard.</p>
            : <p className="alert alert--error" role="alert">Copy failed. Select the preview text or download Markdown instead.</p>)}
          <p className="pack-note"><ShieldCheck size={15} /> Assembled from {included.length} approved {included.length === 1 ? "atom" : "atoms"} with citation links intact. Text generation and publishing are not wired yet.</p>
        </div>
      </aside>
    </div>
  );
}

export function AnalyticsPreview({ overview, knowledge, integrity }: { overview: Overview | null; knowledge: Knowledge[]; integrity: Integrity | null }) {
  const attentionCount = (integrity?.stale_count ?? 0) + (integrity?.conflict_count ?? 0);
  const revisionTotal = knowledge.reduce((total, item) => total + (item.revision_count ?? 0), 0);
  const revisionDepth = knowledge.length ? revisionTotal / knowledge.length : 0;
  const canon = overview?.active_canonical ?? overview?.canonical ?? 0;
  const proposalStatus = overview?.proposals_by_status;

  const byType = Object.entries(
    knowledge.reduce<Record<string, number>>((counts, item) => {
      const key = item.type || "unclassified";
      counts[key] = (counts[key] ?? 0) + 1;
      return counts;
    }, {}),
  ).map(([type, atoms]) => ({ type, atoms }));

  const stages = [
    { label: "Sources captured", value: overview?.sources ?? 0, tone: "", note: "Immutable originals" },
    { label: "Waiting for review", value: proposalStatus?.proposed ?? overview?.pending_reviews ?? 0, tone: "bar--attention", note: "Needs judgement" },
    ...(proposalStatus ? [
      { label: "Approved proposals", value: proposalStatus.approved, tone: "bar--accent", note: "Accepted by review" },
      { label: "Rejected proposals", value: proposalStatus.rejected, tone: "", note: "Declined by review" },
    ] : []),
    { label: "Canonical atoms", value: canon, tone: "bar--accent", note: "Approved and reusable" },
    { label: "Integrity signals", value: attentionCount, tone: "bar--attention", note: "Stale or conflicting" },
  ];
  const peak = Math.max(...stages.map((stage) => stage.value), 1);
  const extracted = canon + (overview?.pending_reviews ?? 0);
  const stageRows = useSortedRows(stages, "value");
  const typeRows = useSortedRows(byType, "atoms");

  return (
    <div className="analytics-layout">
      <section className="metric-strip" aria-label="Intelligence analytics summary">
        <Metric label="Canonical atoms" value={canon} detail="Approved and reusable" icon={<CheckCircle2 />} tone="green" share={extracted ? canon / extracted : 0} shareNote={`${extracted ? Math.round((canon / extracted) * 100) : 0}% of ${extracted} approved and pending claims`} />
        <Metric label="Waiting for review" value={overview?.pending_reviews ?? 0} detail="Proposals needing judgement" icon={<Clock3 />} tone="amber" share={extracted ? (overview?.pending_reviews ?? 0) / extracted : 0} shareNote={`${extracted ? Math.round(((overview?.pending_reviews ?? 0) / extracted) * 100) : 0}% still unreviewed`} />
        <Metric label="Revisions per atom" value={Number(revisionDepth.toFixed(1))} detail={`${revisionTotal} revisions recorded`} icon={<Activity />} tone="blue" />
        <Metric label="Integrity signals" value={attentionCount} detail={attentionCount ? "Stale or conflicting" : "All checks pass"} icon={<ShieldCheck />} tone="violet" />
      </section>

      <section className="analytics-grid">
        <article className="panel-card coverage-card">
          <div className="card-heading"><div><h2>Knowledge coverage</h2><p className="section-sub">How much captured material has passed human review, by stage.</p></div></div>
          <table className="table">
            <thead><tr>
              <SortHeader label="Stage" sortKey="label" sort={stageRows.sort} onSort={stageRows.toggle} />
              <SortHeader label="Count" sortKey="value" sort={stageRows.sort} onSort={stageRows.toggle} numeric />
              <th scope="col" className="share-col">Of largest stage ({peak})</th>
            </tr></thead>
            <tbody>
              {stageRows.sorted.map((stage) => {
                const pct = Math.round((stage.value / peak) * 100);
                return (
                  <tr key={stage.label}>
                    <td className="strong">{stage.label}<span className="stage-note">{stage.note}</span></td>
                    <td className="num">{stage.value.toLocaleString()}</td>
                    <td className="share-col">
                      <span className="share-cell">
                        <span className={`bar ${stage.tone}`} role="img" aria-label={`${stage.value} of ${peak}: largest stage`}><span style={{ width: `${pct}%` }} /></span>
                        <span className="share-value">{stage.value} / {peak}</span>
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </article>

        <article className="panel-card">
          <div className="card-heading"><div><h2>Canon by type</h2><p className="section-sub">Counted from the live canon, not projected.</p></div></div>
          {byType.length ? (
            <table className="table">
              <thead><tr>
                <SortHeader label="Type" sortKey="type" sort={typeRows.sort} onSort={typeRows.toggle} />
                <SortHeader label="Atoms" sortKey="atoms" sort={typeRows.sort} onSort={typeRows.toggle} numeric />
                <th scope="col" className="share-col">Share of canon</th>
              </tr></thead>
              <tbody>
                {typeRows.sorted.map((row) => {
                  const pct = canon ? Math.round((row.atoms / canon) * 100) : 0;
                  return (
                    <tr key={row.type}>
                      <td className="strong">{row.type}</td>
                      <td className="num">{row.atoms.toLocaleString()}</td>
                      <td className="share-col">
                        <span className="share-cell">
                          <span className="bar" role="img" aria-label={`${row.atoms} of ${canon} canonical atoms`}><span style={{ width: `${pct}%` }} /></span>
                          <span className="share-value">{pct}%</span>
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          ) : <p className="muted-line">No approved knowledge yet. Approve a proposal and the breakdown appears here.</p>}
        </article>
      </section>

      <p className="preview-footnote">Reuse and outcome attribution are not measured yet: the Brain records provenance and revisions, not downstream usage. Every figure on this page is counted from stored records. None are estimated.</p>
    </div>
  );
}

export function AuditView({ overview, integrity }: { overview: Overview; integrity: Integrity | null }) {
  const [period, setPeriod] = useState<Period>("all");
  const [action, setAction] = useState("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const actions = [...new Set(overview.recent_activity.map(event => event.action))];
  const events = useMemo(() => filterByPeriod(overview.recent_activity, period).filter(event => action === "all" || event.action === action), [overview.recent_activity, period, action]);
  const selectedEvent = overview.recent_activity.find(event => event.id === selectedId);
  return (
    <div className="audit-layout">
      <section className="timeline-card panel-card">
        <div className="card-heading">
          <div>
            <h2>Recent activity</h2>
            <p className="section-sub">{events.length} of {overview.recent_activity.length} recorded events</p>
          </div>
          <div className="audit-filters"><select aria-label="Filter event action" value={action} onChange={event => setAction(event.target.value)}><option value="all">All actions</option>{actions.map(value => <option key={value} value={value}>{value.replaceAll(".", " ")}</option>)}</select><PeriodFilter period={period} onChange={setPeriod} /></div>
        </div>
        <ol className="audit-timeline">
          {events.map((event) => <li key={event.id}><span className="timeline-dot" /><div><button className="audit-event-button" onClick={() => setSelectedId(event.id)}>{event.action.replaceAll(".", " ")}</button><p>{event.detail}</p></div><time dateTime={event.created_at}>{timeAgo(event.created_at)}</time></li>)}
          {overview.recent_activity.length === 0 && <li className="timeline-empty"><Inbox size={16} aria-hidden="true" /><div><strong>No events yet</strong><p>New workspace events will appear here.</p></div></li>}
          {overview.recent_activity.length > 0 && events.length === 0 && <li className="timeline-empty"><Clock3 size={16} aria-hidden="true" /><div><strong>Nothing in this window</strong><p>Choose All to see older activity.</p></div></li>}
        </ol>
      </section>
      {integrity ? <details open={integrity.issues.length > 0 || undefined} className="integrity-card panel-card">
        <summary><ShieldCheck size={18} /> Integrity · {integrity.stale_count} stale · {integrity.conflict_count} conflicts</summary>
        {integrity?.issues.length ? <ul className="issue-list">{integrity.issues.map((issue, index) => <li key={`${issue.knowledge_id}-${index}`}><TriangleAlert size={16} /><span><strong>{issue.kind.replaceAll("_", " ")}</strong>{issue.detail}<a href={`#/${window.location.hash.startsWith("#/demo/") ? "demo" : "console"}/brain?record=${encodeURIComponent(issue.knowledge_id)}`}>Inspect knowledge</a></span></li>)}</ul> : <div className="all-clear"><CheckCircle2 size={18} className="verified-icon" /><span><strong>All clear</strong>No stale or conflicting knowledge detected.</span></div>}
      </details> : <p role="status">Integrity checks unavailable.</p>}
      {selectedEvent && <Detail title={selectedEvent.action.replaceAll(".", " ")} onClose={() => setSelectedId(null)}><p>{selectedEvent.detail}</p><div className="detail-stat"><span>Recorded</span><strong>{new Date(selectedEvent.created_at).toLocaleString()}</strong></div><div className="detail-stat"><span>Event ID</span><code>{selectedEvent.id}</code></div></Detail>}
    </div>
  );
}

const OAUTH_RESULTS: Record<string, string> = {
  connected: "Account connected. Its token is encrypted on the server and is never shown here.",
  denied: "Consent was declined. Nothing was saved.",
  state_expired: "The sign-in link expired. Start the connection again.",
  invalid_state: "That sign-in link was already used or is not yours. Start the connection again.",
  plugin_not_enabled: "Switch on at least one service before connecting.",
};

const SYNC_LABELS: Record<string, string> = {
  idle: "Scheduled",
  running: "Running",
  paused: "Paused",
  error: "Failed, will retry",
};

type AppHealth = "connected" | "needs_reconnect" | "expired" | "not_connected";
type McpPersonalTarget = {
  id: string;
  plugin_id: string;
  name: string;
  auth_type: McpServer["auth_type"];
};
type AppCatalogCard = {
  key: string;
  title: string;
  description: string;
  category: string;
  health: AppHealth;
  kind: "plugin" | "bridge" | "catalog" | "custom" | "custom-add";
  logoKey?: string;
  plugin?: Plugin;
  app?: McpCatalogEntry;
  server?: McpServer;
  personalServer?: McpPersonalTarget;
  toolkit?: string;
};

function AppCardSection({
  title,
  cards,
  expandedApp,
  onToggle,
  onAction,
  actionLabel,
  actionDisabled,
  healthLabel,
  renderDetails,
  empty,
}: {
  title: string;
  cards: AppCatalogCard[];
  expandedApp: string;
  onToggle: (key: string) => void;
  onAction: (card: AppCatalogCard) => void;
  actionLabel: (card: AppCatalogCard) => string;
  actionDisabled: (card: AppCatalogCard) => boolean;
  healthLabel: (health: AppHealth) => string;
  renderDetails: (card: AppCatalogCard) => ReactNode;
  empty: string;
}) {
  return (
    <section className="app-catalog-section" aria-label={title}>
      <div className="section-heading"><h3>{title} <span className="ob-count">{cards.length}</span></h3></div>
      {cards.length ? (
        <div className="app-catalog-grid">
          {cards.map((card) => (
            <article key={card.key} className={`app-catalog-card health-${card.health}`}>
              <div className="app-catalog-card-heading">
                {card.kind === "custom-add" ? (
                  <span className="app-logo" aria-hidden="true"><Plus size={20} /></span>
                ) : (
                  <AppLogo logoKey={card.logoKey} name={card.title} />
                )}
                <div className="app-catalog-card-heading-copy">
                  <span className="app-category">{card.category}</span>
                  <h4>{card.title}</h4>
                </div>
                <span className={`status-pill status-${card.health}`}>{healthLabel(card.health)}</span>
              </div>
              <p>{card.description}</p>
              <div className="app-catalog-card-actions">
                <button
                  className={actionLabel(card) === "Connected" ? "secondary-button" : "primary-button"}
                  type="button"
                  disabled={actionLabel(card) === "Connected" || actionDisabled(card)}
                  onClick={() => onAction(card)}
                >
                  {actionLabel(card)}
                </button>
                <button
                  className="text-button"
                  type="button"
                  aria-expanded={expandedApp === card.key}
                  onClick={() => onToggle(card.key)}
                >
                  {expandedApp === card.key ? "Hide details" : "Details"}
                </button>
              </div>
              {expandedApp === card.key ? (
                <div className="app-catalog-card-details">{renderDetails(card)}</div>
              ) : null}
            </article>
          ))}
        </div>
      ) : <p className="connection-meta">{empty}</p>}
    </section>
  );
}

export function ConnectorsView({ demo = false, onChanged, onNotice, onError }: { demo?: boolean; onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void }) {
  const client = useBrainClient();
  const [plugins, setPlugins] = useState<Plugin[]>([]);
  const [catalog, setCatalog] = useState<McpCatalogEntry[]>([]);
  const [vaultStatus, setVaultStatus] = useState<VaultStatus | null>(null);
  const [oauthApp, setOauthApp] = useState<PluginOAuthApp | null>(null);
  const [oauthClientId, setOauthClientId] = useState("");
  const [oauthClientSecret, setOauthClientSecret] = useState("");
  const [bridgeAccounts, setBridgeAccounts] = useState<ConnectedAccount[]>([]);
  const [mcpServers, setMcpServers] = useState<McpServer[]>([]);
  const [canManageMcp, setCanManageMcp] = useState(false);
  const [toolPolicies, setToolPolicies] = useState<ToolPolicy[]>([]);
  const [canManageToolPolicies, setCanManageToolPolicies] = useState(false);
  const [connections, setConnections] = useState<Record<string, PluginConnection[]>>({});
  const [loadedConnectionLists, setLoadedConnectionLists] = useState<Set<string>>(() => new Set());
  const [provider, setProvider] = useState("");
  const [connectionId, setConnectionId] = useState("");
  const [documentId, setDocumentId] = useState("");
  const [alias, setAlias] = useState("default");
  const [token, setToken] = useState("");
  const [oneTimeToken, setOneTimeToken] = useState("");
  const [jobs, setJobs] = useState<SyncJob[]>([]);
  const [toolCalls, setToolCalls] = useState<ToolCall[]>([]);
  const [toolValues, setToolValues] = useState<Record<string, Record<string, unknown>>>({});
  const [toolResults, setToolResults] = useState<Record<string, ToolRunResult>>({});
  const [captureResults, setCaptureResults] = useState<Record<string, boolean>>({});
  const [syncService, setSyncService] = useState("");
  const [mcpName, setMcpName] = useState("");
  const [mcpSlug, setMcpSlug] = useState("");
  const [mcpUrl, setMcpUrl] = useState("");
  const [mcpAuthType, setMcpAuthType] = useState<McpServer["auth_type"]>("token");
  const [mcpTokens, setMcpTokens] = useState<Record<string, string>>({});
  const [mcpAliases, setMcpAliases] = useState<Record<string, string>>({});
  const [policyName, setPolicyName] = useState("");
  const [policyPattern, setPolicyPattern] = useState("");
  const [policyEffect, setPolicyEffect] = useState<ToolPolicy["effect"]>("deny");
  const [policyDomains, setPolicyDomains] = useState("");
  const [policyAgentKeysOnly, setPolicyAgentKeysOnly] = useState(false);
  const [catalogQuery, setCatalogQuery] = useState("");
  const [catalogFilter, setCatalogFilter] = useState<"all" | "connected" | "attention">("all");
  const [expandedApp, setExpandedApp] = useState("");
  const [bridgeToolkit, setBridgeToolkit] = useState("x");
  const [bridgeOpen, setBridgeOpen] = useState(
    () =>
      window.location.hash.split("?")[0].endsWith("/connections") ||
      window.location.search.includes("session_uri=") ||
      window.location.search.includes("error="),
  );
  const [advancedOpen, setAdvancedOpen] = useState(true);
  const [copiedValue, setCopiedValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    setLoadedConnectionLists(new Set());
    try {
      const plugins = await client.plugins();
      const [catalogResult, vaultResult, oauthResult, accountResult] = await Promise.allSettled([
        client.mcpCatalog(),
        client.vaultStatus(),
        client.pluginOAuthApp("google"),
        client.connectedAccounts(),
      ]);
      const catalogEntries =
        catalogResult.status === "fulfilled" && Array.isArray(catalogResult.value?.entries)
          ? catalogResult.value.entries
          : [];
      setCatalog(catalogEntries);
      setVaultStatus(vaultResult.status === "fulfilled" ? vaultResult.value : null);
      const app = oauthResult.status === "fulfilled" ? oauthResult.value : null;
      setOauthApp(app && typeof app.source === "string" ? app : null);
      if (app && typeof app.client_id === "string") setOauthClientId(app.client_id);
      setBridgeAccounts(accountResult.status === "fulfilled" && Array.isArray(accountResult.value) ? accountResult.value : []);
      let servers: McpServer[] = [];
      let canManage = false;
      try {
        const result = await client.mcpServers();
        if (Array.isArray(result)) {
          servers = result;
          canManage = true;
        }
      } catch {
        canManage = false;
      }
      let policies: ToolPolicy[] = [];
      let canManagePolicies = false;
      try {
        const result = await client.toolPolicies();
        if (Array.isArray(result)) {
          policies = result;
          canManagePolicies = true;
        }
      } catch {
        canManagePolicies = false;
      }
      const rows = plugins.filter((plugin) =>
        plugin.can_ingest || plugin.can_sync || plugin.id.startsWith("mcp-") || plugin.auth_type === "bridge",
      );
      setPlugins(rows);
      setMcpServers(servers);
      setCanManageMcp(canManage);
      setToolPolicies(policies);
      setCanManageToolPolicies(canManagePolicies);
      const connectionResults = await Promise.all(rows.map(async (plugin) => {
        try {
          return {
            pluginId: plugin.id,
            connections: await client.pluginConnections(plugin.id),
            loaded: true,
          };
        } catch {
          return { pluginId: plugin.id, connections: [], loaded: false };
        }
      }));
      const knownEmptyPluginIds = catalogEntries
        .filter((entry) =>
          !entry.installed_server_id &&
          !rows.some((plugin) => plugin.id === `mcp-${entry.slug}`) &&
          !servers.some((server) => server.slug === entry.slug),
        )
        .map((entry) => `mcp-${entry.slug}`);
      setConnections(
        Object.fromEntries(connectionResults.map(({ pluginId, connections }) => [pluginId, connections])),
      );
      setLoadedConnectionLists(new Set([
        ...connectionResults.filter((result) => result.loaded).map((result) => result.pluginId),
        ...knownEmptyPluginIds,
      ]));
      setJobs(rows.some((plugin) => plugin.can_sync) ? await client.syncJobs() : []);
      try {
        setToolCalls(await client.toolCalls());
      } catch {
        setToolCalls([]);
      }
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, [client]);

  useEffect(() => {
    queueMicrotask(() => void load());
  }, [load]);

  useEffect(() => {
    const [hash, query = ""] = window.location.hash.split("?");
    const result = new URLSearchParams(query).get("oauth");
    if (!result) return;
    window.history.replaceState(null, "", `${window.location.pathname}${hash}`);
    const message = OAUTH_RESULTS[result] ?? "The provider did not connect. Nothing was saved.";
    queueMicrotask(() => (result === "connected" ? onNotice(message) : onError(message)));
  }, [onNotice, onError]);

  const contentPlugins = plugins.filter((plugin) => plugin.auth_type !== "bridge" && !plugin.id.startsWith("mcp-"));
  const ready = contentPlugins.filter(isSwitchedOn);
  const current = contentPlugins.find((plugin) => plugin.id === provider) ?? contentPlugins.find(isSwitchedOn);
  const providerOptions = current && !ready.some((plugin) => plugin.id === current.id) ? [current, ...ready] : ready;
  const saved = current ? connections[current.id] ?? [] : [];
  const usableSaved = saved.filter((row) => row.status === "active");
  const selected = usableSaved.find((row) => row.id === connectionId) ?? usableSaved[0];
  const syncable = current?.can_sync ? current.services.filter((service) => service.enabled) : [];
  const chosenService = syncable.find((service) => service.id === syncService) ?? syncable[0];
  const currentJobs = current ? jobs.filter((job) => job.plugin_id === current.id) : [];

  function updateToolValue(toolName: string, key: string, value: unknown) {
    setToolValues((previous) => ({
      ...previous,
      [toolName]: { ...previous[toolName], [key]: value },
    }));
  }

  async function submitTool(
    event: FormEvent<HTMLFormElement>,
    tool: PluginTool,
    connection: PluginConnection,
  ) {
    event.preventDefault();
    const arguments_ = toolValues[tool.name] ?? {};
    const args = Object.fromEntries(
      Object.entries(arguments_).filter(([, value]) => value !== undefined && value !== ""),
    );
    const properties = (tool.input_schema.properties ?? {}) as Record<string, Record<string, unknown>>;
    for (const [key, property] of Object.entries(properties)) {
      if (property.type === "boolean" && !(key in args)) args[key] = false;
    }
    await run(async () => {
      if (tool.risk === "read") {
        const result = await client.runTool(tool.name, {
          connection_id: connection.id,
          arguments: args,
          capture: captureResults[tool.name] ?? false,
        });
        setToolResults((previous) => ({ ...previous, [tool.name]: result }));
        if (result.source_id) await onChanged();
        try {
          setToolCalls(await client.toolCalls());
        } catch {
          setToolCalls([]);
        }
      } else {
        await client.stageAction(tool.name, connection.alias, args, connection.id);
        onNotice("Staged for approval. Nothing was sent yet.");
        try {
          setToolCalls(await client.toolCalls());
        } catch {
          setToolCalls([]);
        }
      }
    }, "The tool could not be run.");
  }

  async function run(work: () => Promise<void>, fallback: string) {
    setBusy(true);
    try {
      await work();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : fallback);
    } finally {
      setBusy(false);
    }
  }

  function toggle(plugin: Plugin, serviceId: string, on: boolean) {
    const services = plugin.services.filter((service) => (service.id === serviceId ? on : service.enabled)).map((service) => service.id);
    return run(async () => {
      await client.updatePlugin(plugin.id, { enabled: services.length > 0, services });
      await load();
    }, "The plugin could not be changed.");
  }

  function saveConnection(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!current) return;
    return run(async () => {
      const row = await client.savePluginConnection(current.id, { alias, access_token: token });
      setToken("");
      setConnectionId(row.id);
      onNotice("Connection saved. The token is encrypted on the server and is never shown again.");
      await load();
    }, "The connection could not be saved.");
  }

  function revoke(row: PluginConnection) {
    return run(async () => {
      await client.revokePluginConnection(row.plugin_id, row.id);
      onNotice(`Revoked ${row.alias}. Its token was deleted.`);
      await load();
    }, "The connection could not be revoked.");
  }

  function connectOAuth(plugin = current, connectionAlias = alias) {
    if (!plugin) return;
    return run(async () => {
      if (!plugin.services.some((service) => service.enabled) && plugin.services[0]) {
        await client.updatePlugin(plugin.id, { enabled: true, services: [plugin.services[0].id] });
      }
      const { authorize_url } = await client.startPluginOAuth(plugin.id, connectionAlias);
      oauthNavigation.go(authorize_url);
    }, "The connection could not be started.");
  }

  function connectCatalogApp(app: McpCatalogEntry, connectionAlias?: string) {
    const aliasToUse = connectionAlias ?? freshConnectionAlias(`mcp-${app.slug}`);
    if (!aliasToUse) return;
    return startCatalogConnection(app, aliasToUse);
  }

  function startCatalogConnection(app: McpCatalogEntry, connectionAlias: string) {
    return run(async () => {
      try {
        const { authorization_url } = await client.connectMcpCatalog(app.slug, connectionAlias);
        oauthNavigation.go(authorization_url);
      } catch (requestError) {
        const message = requestError instanceof Error ? requestError.message : "";
        if (message.includes("mcp_oauth_registration_refused") || message.includes("mcp_oauth_needs_registration")) {
          onError("This app doesn't allow automatic sign-in yet; add it as a custom server with a token.");
          return;
        }
        throw requestError;
      }
    }, "The app connection could not be started.");
  }

  function enableMcpTools(server: McpServer, scope: "read" | "all") {
    return run(async () => {
      const result = await client.enableMcpServerTools(server.id, scope);
      const skipped: string[] = [];
      if (result.skipped_screened > 0) skipped.push(`${result.skipped_screened} flagged`);
      if (result.skipped_out_of_scope > 0) skipped.push(`${result.skipped_out_of_scope} out of scope`);
      if ((result.skipped_changed ?? 0) > 0) {
        skipped.push(`${result.skipped_changed} changed while enabling`);
      }
      const messages = [`Enabled ${result.enabled} ${scope === "read" ? "read" : "reviewed-safe"} tools.`];
      if (skipped.length) messages.push(`${skipped.join(", ")} stayed disabled.`);
      if (server.tools.some((tool) => tool.status === "changed")) {
        messages.push("Tools marked Changed need review before they can be enabled.");
      }
      onNotice(messages.join(" "));
      await load();
    }, "MCP tools could not be enabled.");
  }

  async function saveOAuthApp(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    try {
      const result = await client.savePluginOAuthApp("google", {
        client_id: oauthClientId,
        ...(oauthClientSecret ? { client_secret: oauthClientSecret } : {}),
      });
      setOauthApp(result);
      setOauthClientId(result.client_id ?? "");
      setOauthClientSecret("");
      onNotice("OAuth app saved. The secret is stored encrypted and will not be shown again.");
      await load();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "The OAuth app could not be saved.");
    } finally {
      setBusy(false);
    }
  }

  function deleteOAuthApp() {
    return run(async () => {
      await client.deletePluginOAuthApp("google");
      setOauthApp(null);
      setOauthClientId("");
      setOauthClientSecret("");
      onNotice("Console OAuth app removed.");
      await load();
    }, "The OAuth app could not be removed.");
  }

  async function copyCatalogValue(value: string, key: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedValue(key);
      window.setTimeout(() => setCopiedValue(""), 1600);
    } catch {
      onError("Copy failed. Select the value and copy it manually.");
    }
  }

  function createMcpServer(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    return run(async () => {
      await client.createMcpServer({
        name: mcpName,
        slug: mcpSlug,
        url: mcpUrl,
        auth_type: mcpAuthType,
      });
      setMcpName("");
      setMcpSlug("");
      setMcpUrl("");
      onNotice("MCP server added. Refresh its tools, then review each definition before enabling it.");
      await load();
    }, "The MCP server could not be added.");
  }

  function saveMcpToken(server: McpPersonalTarget, connectionAlias: string) {
    const accessToken = mcpTokens[server.id] ?? "";
    if (!accessToken) return;
    return run(async () => {
      await client.savePluginConnection(server.plugin_id, {
        alias: connectionAlias,
        access_token: accessToken,
        account_label: server.name,
      });
      setMcpTokens((previous) => ({ ...previous, [server.id]: "" }));
      onNotice("Connection saved. The token is encrypted on the server and is never shown again.");
      await load();
    }, "The MCP server connection could not be saved.");
  }

  function connectMcpWithoutAuth(server: McpPersonalTarget, connectionAlias: string) {
    return run(async () => {
      await client.savePluginConnection(server.plugin_id, {
        alias: connectionAlias,
        account_label: server.name,
      });
      onNotice(`Connected ${connectionAlias}. No authentication is required.`);
      await load();
    }, "The MCP server connection could not be saved.");
  }

  function connectMcpOAuth(server: McpPersonalTarget, connectionAlias: string) {
    return startMcpOAuth(server, connectionAlias);
  }

  function connectMcpOAuthWithFreshAlias(server: McpPersonalTarget) {
    if (!mcpOAuthEnabled(server.plugin_id)) return;
    const connectionAlias = freshConnectionAlias(server.plugin_id);
    if (!connectionAlias) return;
    return connectMcpOAuth(server, connectionAlias);
  }

  function connectMcpOAuthFromAdvanced(server: McpPersonalTarget) {
    if (!mcpOAuthEnabled(server.plugin_id)) return;
    const reconnectable = reconnectableConnections(server.plugin_id);
    if (reconnectable.length === 1) {
      return connectMcpOAuth(server, reconnectable[0].alias);
    }
    if (reconnectable.length > 1) {
      const app = catalog.find((entry) => entry.slug === server.plugin_id.slice(4));
      setExpandedApp(app ? `catalog:${app.slug}` : `custom:${server.id}`);
      setAdvancedOpen(false);
      return;
    }
    return connectMcpOAuthWithFreshAlias(server);
  }

  function startMcpOAuth(server: McpPersonalTarget, connectionAlias: string) {
    return run(async () => {
      const { authorize_url } = await client.startPluginOAuth(server.plugin_id, connectionAlias);
      oauthNavigation.go(authorize_url);
    }, "The MCP server connection could not be started.");
  }

  function refreshMcpServer(server: McpServer) {
    return run(async () => {
      await client.refreshMcpServer(server.id);
      onNotice("Tool definitions refreshed. New or changed tools require review.");
      await load();
    }, "MCP tools could not be refreshed.");
  }

  function updateMcpTool(server: McpServer, tool: McpServerTool, change: { status?: "enabled" | "disabled"; risk?: McpServerTool["risk"] }) {
    return run(async () => {
      await client.updateMcpServerTool(server.id, tool.id, change);
      await load();
    }, "The MCP tool could not be updated.");
  }

  function updateMcpServer(server: McpServer, status: McpServer["status"]) {
    return run(async () => {
      await client.updateMcpServer(server.id, status);
      await load();
    }, "The MCP server status could not be changed.");
  }

  function deleteMcpServer(server: McpServer) {
    if (!window.confirm(`Delete ${server.name}? Its connections and grants will be revoked.`)) return;
    return run(async () => {
      await client.deleteMcpServer(server.id);
      onNotice(`${server.name} deleted. Its connection and grants were revoked.`);
      await load();
    }, "The MCP server could not be deleted.");
  }

  function createToolPolicy(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const recipientDomains = policyDomains
      .split(",")
      .map((domain) => domain.trim().toLowerCase())
      .filter(Boolean);
    return run(async () => {
      await client.createToolPolicy({
        name: policyName,
        tool_pattern: policyPattern,
        effect: policyEffect,
        recipient_domains: recipientDomains.length ? recipientDomains : null,
        applies_to: policyAgentKeysOnly ? "agent_keys" : "all",
        enabled: true,
      });
      setPolicyName("");
      setPolicyPattern("");
      setPolicyDomains("");
      setPolicyAgentKeysOnly(false);
      onNotice("Tool rule added.");
      await load();
    }, "The tool rule could not be added.");
  }

  function updateToolPolicy(policy: ToolPolicy, change: ToolPolicyChange) {
    return run(async () => {
      await client.updateToolPolicy(policy.id, change);
      await load();
    }, "The tool rule could not be updated.");
  }

  function deleteToolPolicy(policy: ToolPolicy) {
    return run(async () => {
      await client.deleteToolPolicy(policy.id);
      await load();
    }, "The tool rule could not be deleted.");
  }

  function startSync(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected || !chosenService) return;
    return run(async () => {
      await client.createSyncJob({ connection_id: selected.id, service: chosenService.id });
      onNotice(`${current?.name} ${chosenService.name} will sync into the review queue. Nothing becomes canonical until you approve it.`);
      await load();
    }, "Sync could not be started.");
  }

  function syncNow(job: SyncJob) {
    return run(async () => {
      await client.runSyncJob(job.id);
      onNotice("Queued. The worker syncs it on its next check.");
      await load();
    }, "Sync could not be queued.");
  }

  function instantUpdates(job: SyncJob, enabled: boolean) {
    return run(async () => {
      if (enabled) await client.startSyncJobPush(job.id);
      else await client.stopSyncJobPush(job.id);
      onNotice(enabled
        ? "Instant updates enabled. Notifications only queue the normal sync."
        : "Instant updates stopped. Scheduled sync continues.");
      await load();
    }, "Instant updates could not be changed.");
  }

  function stopSync(job: SyncJob) {
    return run(async () => {
      await client.deleteSyncJob(job.id);
      onNotice("Sync stopped. Sources it already brought in stay.");
      await load();
    }, "Sync could not be stopped.");
  }

  function ingest(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!current || (!selected && !oneTimeToken)) return;
    const credential = selected ? { connection_id: selected.id } : { access_token: oneTimeToken };
    return run(async () => {
      await client.connectorIngest(current.id, { document_id: documentId, ...credential });
      onNotice("Document ingested. Its proposals are in the Inbox for review. Not yet canonical.");
      setDocumentId("");
      setOneTimeToken("");
      await onChanged();
    }, "Connector fetch failed.");
  }

  function connectionHealth(row: PluginConnection): AppHealth {
    if (row.health === "needs_reconnect") return "needs_reconnect";
    if (row.health === "connected") return "connected";
    if (row.status === "needs_reconnect") return "needs_reconnect";
    if (row.status === "active" && row.credential_state === "stored") return "connected";
    return "expired";
  }

  function reconnectableConnections(pluginId: string): PluginConnection[] {
    return (connections[pluginId] ?? []).filter(
      (row) => row.status !== "revoked" && connectionHealth(row) !== "connected",
    );
  }

  function mcpOAuthEnabled(pluginId: string): boolean {
    const pluginEnabled = plugins.some((plugin) => plugin.id === pluginId && plugin.enabled);
    const server = mcpServers.find((row) => row.plugin_id === pluginId);
    return pluginEnabled && (!server || server.status === "active");
  }

  function freshConnectionAlias(pluginId: string): string | null {
    if (!loadedConnectionLists.has(pluginId)) return null;
    const existing = new Set((connections[pluginId] ?? []).map((row) => row.alias));
    const base = alias.trim() || "default";
    if (!existing.has(base)) return base;
    for (let index = 2; index < 1000; index += 1) {
      const suffix = `-${index}`;
      const candidate = `${base.slice(0, 63 - suffix.length)}${suffix}`;
      if (!existing.has(candidate)) return candidate;
    }
    let index = 1000;
    while (true) {
      const suffix = `-${index}`;
      const candidate = `${base.slice(0, 63 - suffix.length)}${suffix}`;
      if (!existing.has(candidate)) return candidate;
      index += 1;
    }
  }

  function pluginHealth(pluginId: string): AppHealth {
    const health = (connections[pluginId] ?? [])
      .filter((row) => row.status !== "revoked")
      .map(connectionHealth);
    if (health.includes("connected")) return "connected";
    if (health.includes("needs_reconnect")) return "needs_reconnect";
    return health.length ? "expired" : "not_connected";
  }

  function bridgeHealth(toolkit: string): AppHealth {
    const rows = bridgeAccounts.filter((account) => account.toolkit_slug === toolkit);
    if (rows.some((account) => account.status.toUpperCase() === "ACTIVE")) return "connected";
    if (rows.length) return "needs_reconnect";
    return "not_connected";
  }

  const installedCatalogServer = (app: McpCatalogEntry): McpPersonalTarget | null => {
    const server =
      mcpServers.find((row) => row.slug === app.slug) ??
      mcpServers.find((row) => row.id === app.installed_server_id);
    if (server) return server;
    if (!app.installed_server_id || !app.installed_server_auth_type) return null;
    return {
      id: app.installed_server_id,
      plugin_id: `mcp-${app.slug}`,
      name: app.installed_server_name ?? app.name,
      auth_type: app.installed_server_auth_type,
    };
  };
  const catalogSlugs = new Set(catalog.map((app) => app.slug));
  const knownMcpPlugins = new Set([
    ...mcpServers.map((server) => server.plugin_id),
    ...catalog.map((app) => `mcp-${app.slug}`),
  ]);
  const appCards: AppCatalogCard[] = [
    ...contentPlugins.map((plugin) => ({
      key: plugin.id,
      title: plugin.name,
      description: plugin.description,
      category: plugin.can_sync ? "Content & sync" : "Content",
      health: pluginHealth(plugin.id),
      kind: "plugin" as const,
      logoKey: plugin.id,
      plugin,
    })),
    ...(["linkedin", "x"] as const).map((toolkit) => ({
      key: toolkit,
      title: toolkit === "x" ? "X" : "LinkedIn",
      description: "Connect a social account and keep publishing staged for human approval.",
      category: "Social",
      health: bridgeHealth(toolkit),
      kind: "bridge" as const,
      logoKey: toolkit,
      toolkit,
    })),
    ...catalog
      .filter((app) => {
        const authType = installedCatalogServer(app)?.auth_type ?? app.installed_server_auth_type;
        return !authType || authType === "oauth";
      })
      .map((app) => {
        const personalServer = installedCatalogServer(app);
        return {
          key: `catalog:${app.slug}`,
          title: app.name,
          description: app.description,
          category: app.category,
          health: personalServer ? pluginHealth(personalServer.plugin_id) : app.connection_health,
          kind: "catalog" as const,
          logoKey: app.slug,
          app,
          server: mcpServers.find((row) => row.slug === app.slug) ??
            mcpServers.find((row) => row.id === app.installed_server_id),
          personalServer: personalServer ?? undefined,
        };
      }),
    ...catalog
      .filter((app) => {
        const authType = installedCatalogServer(app)?.auth_type ?? app.installed_server_auth_type;
        return Boolean(authType && authType !== "oauth");
      })
      .map((app) => {
        const personalServer = installedCatalogServer(app);
        return {
          key: `custom:${app.installed_server_id ?? app.slug}`,
          title: personalServer?.name ?? app.name,
          description: `Custom MCP server · ${app.installed_server_url ?? app.url}`,
          category: "Custom MCP",
          health: personalServer ? pluginHealth(personalServer.plugin_id) : app.connection_health,
          kind: "custom" as const,
          logoKey: app.slug,
          app,
          server: mcpServers.find((row) => row.slug === app.slug) ??
            mcpServers.find((row) => row.id === app.installed_server_id),
          personalServer: personalServer ?? undefined,
        };
      }),
    ...plugins
      .filter((plugin) => plugin.id.startsWith("mcp-") && !knownMcpPlugins.has(plugin.id))
      .map((plugin) => ({
        key: `custom:${plugin.id}`,
        title: plugin.name,
        description: plugin.description,
        category: "Custom MCP",
        health: pluginHealth(plugin.id),
        kind: "custom" as const,
        plugin,
      })),
    ...mcpServers
      .filter((server) => !catalogSlugs.has(server.slug))
      .map((server) => ({
        key: `custom:${server.id}`,
        title: server.name,
        description: `Custom MCP server · ${server.url}`,
        category: "Custom MCP",
        health: pluginHealth(server.plugin_id),
        kind: "custom" as const,
        server,
        personalServer: server,
      })),
    {
      key: "custom:add",
      title: "Add a custom MCP server",
      description: "Connect a private or provider-hosted MCP endpoint with token, OAuth, or no authentication.",
      category: "Custom MCP",
      health: "not_connected",
      kind: "custom-add",
    },
  ];
  const matchingApps = appCards.filter((card) => {
    const query = catalogQuery.trim().toLowerCase();
    return !query || `${card.title} ${card.description} ${card.category}`.toLowerCase().includes(query);
  });
  const connectedApps = matchingApps.filter((card) => card.health === "connected");
  const availableApps = matchingApps.filter((card) => card.health !== "connected");
  const attentionApps = matchingApps.filter(
    (card) => card.health === "needs_reconnect" || card.health === "expired",
  );

  function cardActionDisabled(card: AppCatalogCard): boolean {
    let pluginId = "";
    if (card.kind === "plugin" && card.plugin?.auth_type === "oauth2" && card.plugin.oauth_ready) {
      pluginId = card.plugin.id;
    } else if (card.kind === "catalog" && card.app) {
      pluginId = `mcp-${card.app.slug}`;
    } else if (card.kind === "custom" && !card.app) {
      const server = card.personalServer ?? card.server;
      if (server?.auth_type === "oauth") {
        pluginId = server.plugin_id;
      } else if (
        card.plugin?.auth_type === "oauth" ||
        (card.plugin?.auth_type === "oauth2" && card.plugin.oauth_ready)
      ) {
        pluginId = card.plugin.id;
      }
    }
    return Boolean(pluginId && !loadedConnectionLists.has(pluginId));
  }

  function cardButtonLabel(card: AppCatalogCard) {
    if (card.kind === "custom-add") return canManageMcp ? "Add custom server" : "Ask admin";
    if (card.kind === "plugin" && card.plugin?.auth_type === "oauth2" && !card.plugin.oauth_ready) {
      return "Set up once";
    }
    let pluginId = "";
    let supportsOAuthReconnect = false;
    if (card.kind === "plugin" && card.plugin?.auth_type === "oauth2") {
      pluginId = card.plugin.id;
      supportsOAuthReconnect = true;
    } else if (card.kind === "catalog" && card.app) {
      pluginId = `mcp-${card.app.slug}`;
      supportsOAuthReconnect = true;
    } else if (card.kind === "custom" && card.personalServer?.auth_type === "oauth") {
      pluginId = card.personalServer.plugin_id;
      supportsOAuthReconnect = true;
    } else if (card.kind === "custom" && card.plugin?.auth_type === "oauth") {
      pluginId = card.plugin.id;
      supportsOAuthReconnect = true;
    }
    if (supportsOAuthReconnect) {
      const eligible = reconnectableConnections(pluginId);
      if (eligible.length === 1) return "Reconnect";
      if (eligible.length > 1) return "Choose connection";
    }
    if (card.health === "connected") return "Connected";
    if (card.kind === "catalog" && card.app && !card.app.installed_server_id && !canManageMcp) return "Set up once";
    if (card.kind === "custom" && card.personalServer?.auth_type === "token") {
      return "Update connection";
    }
    if (card.kind === "bridge") return "Set up once";
    return "Connect";
  }

  function connectAppCard(card: AppCatalogCard) {
    if (card.kind === "plugin" && card.plugin) {
      setProvider(card.plugin.id);
      if (card.plugin.auth_type === "oauth2" && card.plugin.oauth_ready) {
        const reconnectable = reconnectableConnections(card.plugin.id);
        if (reconnectable.length > 1) {
          setExpandedApp(card.key);
          return;
        }
        const connectionAlias = reconnectable[0]?.alias ?? freshConnectionAlias(card.plugin.id);
        if (!connectionAlias) return;
        return connectOAuth(card.plugin, connectionAlias);
      }
      setExpandedApp(card.key);
      return;
    }
    if (card.kind === "bridge" && card.toolkit) {
      setBridgeToolkit(card.toolkit);
      setBridgeOpen(true);
      setExpandedApp(card.key);
      document.getElementById("bridge-connections")?.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    if (card.kind === "catalog" && card.app) {
      if (!card.app.installed_server_id && !canManageMcp) {
        onNotice("Ask a workspace admin to add this app once. You can connect it after installation.");
        return;
      }
      const pluginId = `mcp-${card.app.slug}`;
      const reconnectable = reconnectableConnections(pluginId);
      if (reconnectable.length > 1) {
        setExpandedApp(card.key);
        return;
      }
      const connectionAlias = reconnectable[0]?.alias ?? freshConnectionAlias(pluginId);
      if (!connectionAlias) return;
      return connectCatalogApp(card.app, connectionAlias);
    }
    if (card.kind === "custom" && card.app) {
      setExpandedApp(card.key);
      return;
    }
    if (card.kind === "custom-add") {
      if (!canManageMcp) {
        onNotice("Ask a workspace admin to add a custom MCP server.");
        return;
      }
      setExpandedApp(card.key);
      setAdvancedOpen(true);
      document.getElementById("custom-mcp-form")?.scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    if (card.kind === "custom") {
      if (card.server) {
        if (card.server.auth_type === "oauth") {
          const reconnectable = reconnectableConnections(card.server.plugin_id);
          if (reconnectable.length > 1) {
            setExpandedApp(card.key);
            return;
          }
          const connectionAlias = reconnectable[0]?.alias ?? freshConnectionAlias(card.server.plugin_id);
          if (!connectionAlias) return;
          return connectMcpOAuth(card.server, connectionAlias);
        }
        setProvider(card.server.plugin_id);
        setExpandedApp(card.key);
        setAdvancedOpen(true);
        return;
      }
      if (card.plugin) {
        setProvider(card.plugin.id);
        if (card.plugin.auth_type === "oauth2" && card.plugin.oauth_ready) {
          const reconnectable = reconnectableConnections(card.plugin.id);
          if (reconnectable.length > 1) {
            setExpandedApp(card.key);
            return;
          }
          const connectionAlias = reconnectable[0]?.alias ?? freshConnectionAlias(card.plugin.id);
          if (!connectionAlias) return;
          return connectOAuth(card.plugin, connectionAlias);
        }
        if (card.plugin.auth_type === "oauth") {
          const reconnectable = reconnectableConnections(card.plugin.id);
          if (reconnectable.length > 1) {
            setExpandedApp(card.key);
            return;
          }
          const connectionAlias = reconnectable[0]?.alias ?? freshConnectionAlias(card.plugin.id);
          if (!connectionAlias) return;
          return connectMcpOAuth(
            {
              id: card.plugin.id,
              plugin_id: card.plugin.id,
              name: card.plugin.name,
              auth_type: "oauth",
            },
            connectionAlias,
          );
        }
        setExpandedApp(card.key);
        setAdvancedOpen(true);
      }
    }
  }

  function healthLabel(health: AppHealth) {
    if (health === "connected") return "Connected";
    if (health === "needs_reconnect") return "Needs reconnect";
    if (health === "expired") return "Expired";
    return "Available";
  }

  function renderMcpPersonalConnections(server: McpPersonalTarget): ReactNode {
    const rows = connections[server.plugin_id] ?? [];
    const connectionAlias = mcpAliases[server.id] ?? "default";
    const existing = rows.find((row) => row.alias === connectionAlias);
    const hasActiveAlias = rows.some((row) => row.status === "active");
    return (
      <section className="app-mcp-personal-connections">
        <h5>My connections</h5>
        {rows.length ? (
          <ul className="connection-list">
            {rows.map((row) => {
              const health = connectionHealth(row);
              return (
                <li className="connection-row" key={row.id}>
                  <span className="connection-alias">{row.alias}</span>
                  <span className={`status-pill status-${health}`}>{healthLabel(health)}</span>
                  {server.auth_type === "oauth" && reconnectableConnections(server.plugin_id).some((candidate) => candidate.id === row.id) ? (
                    <button className="text-button" disabled={busy} onClick={() => void connectMcpOAuth(server, row.alias)}>
                      Reconnect
                    </button>
                  ) : null}
                  {server.auth_type === "none" && ["revoked", "needs_reconnect"].includes(row.status) ? (
                    <button className="text-button" disabled={busy} onClick={() => void connectMcpWithoutAuth(server, row.alias)}>
                      Reconnect
                    </button>
                  ) : null}
                  <button className="text-button" disabled={busy} onClick={() => void revoke(row)}>
                    Disconnect
                  </button>
                </li>
              );
            })}
          </ul>
        ) : <p className="connection-meta">No personal connections yet.</p>}
        {server.auth_type === "oauth" && mcpOAuthEnabled(server.plugin_id) ? (
          <button
            className="primary-button"
            disabled={busy || !loadedConnectionLists.has(server.plugin_id)}
            onClick={() => void connectMcpOAuthWithFreshAlias(server)}
          >
            Add another account
          </button>
        ) : null}
        {server.auth_type === "token" ? (
          <form
            className="ingest-form"
            onSubmit={(event) => {
              event.preventDefault();
              void saveMcpToken(server, connectionAlias);
            }}
          >
            <div className="form-field">
              <label htmlFor={`mcp-alias-detail-${server.id}`}>Connection alias</label>
              <input
                id={`mcp-alias-detail-${server.id}`}
                value={connectionAlias}
                onChange={(event) =>
                  setMcpAliases((previous) => ({ ...previous, [server.id]: event.target.value }))
                }
                required
                maxLength={63}
                pattern="[a-z0-9][a-z0-9_-]{0,62}"
              />
            </div>
            <div className="form-field">
              <label htmlFor={`mcp-token-detail-${server.id}`}>
                {existing ? `Replace token for ${connectionAlias}` : "Bearer token"}
              </label>
              <input
                id={`mcp-token-detail-${server.id}`}
                type="password"
                autoComplete="new-password"
                value={mcpTokens[server.id] ?? ""}
                onChange={(event) =>
                  setMcpTokens((previous) => ({ ...previous, [server.id]: event.target.value }))
                }
                required
                maxLength={8192}
              />
            </div>
            <button className="primary-button" disabled={busy || !(mcpTokens[server.id] ?? "")}>
              {existing ? "Replace token" : "Save connection"}
            </button>
          </form>
        ) : null}
        {server.auth_type === "none" && !hasActiveAlias ? (
          <button
            className="primary-button"
            disabled={busy || !loadedConnectionLists.has(server.plugin_id)}
            onClick={() => {
              const connectionAlias = freshConnectionAlias(server.plugin_id);
              if (connectionAlias) void connectMcpWithoutAuth(server, connectionAlias);
            }}
          >
            Connect
          </button>
        ) : null}
      </section>
    );
  }

  function renderAppCardDetails(card: AppCatalogCard): ReactNode {
    if (card.kind === "plugin" && card.plugin) {
      const plugin = card.plugin;
      const rows = connections[plugin.id] ?? [];
      return (
        <>
          {plugin.services.length ? (
            <div>
              <h5>Services</h5>
              <ul className="app-service-list">
                {plugin.services.map((service) => (
                  <li key={service.id}>
                    <label>
                      <input
                        type="checkbox"
                        checked={service.enabled}
                        disabled={busy}
                        onChange={(event) => void toggle(plugin, service.id, event.target.checked)}
                      />
                      {service.name}
                    </label>
                    <span>{service.scopes.length ? service.scopes.length : ""}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {rows.length ? (
            <div>
              <h5>Connections</h5>
              <ul className="connection-list">
                {rows.map((row) => {
                  const health = connectionHealth(row);
                  return (
                    <li className="connection-row" key={row.id}>
                      <span className="connection-alias">{row.alias}</span>
                      <span className={`status-pill status-${health}`}>{healthLabel(health)}</span>
                      {plugin.auth_type === "oauth2" &&
                      reconnectableConnections(plugin.id).some((candidate) => candidate.id === row.id) ? (
                        <button className="text-button" disabled={busy} onClick={() => void connectOAuth(plugin, row.alias)}>
                          Reconnect
                        </button>
                      ) : null}
                      <button className="text-button" disabled={busy} onClick={() => void revoke(row)}>
                        Disconnect
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : null}
          {plugin.auth_type === "oauth2" && plugin.id === "google" ? (
            <section className="oauth-setup-panel">
              <div className="section-heading">
                <div>
                  <h5>Google OAuth setup</h5>
                  <p>
                    {oauthApp?.source === "console"
                      ? "Console-managed app"
                      : oauthApp?.source === "server"
                        ? "Using the server-managed app"
                        : "Set up your Google app once. Its secret stays encrypted on the server."}
                  </p>
                </div>
                {oauthApp?.has_secret ? <span className="status-pill status-active">Secret saved</span> : null}
              </div>
              {oauthApp?.setup?.steps.length ? (
                <ol>
                  {oauthApp.setup.steps.map((step) => <li key={step}>{step}</li>)}
                </ol>
              ) : (
                <ol>
                  <li>Create an OAuth client in Google Cloud Console.</li>
                  <li>Add the redirect URI below to your authorized redirect URIs.</li>
                  <li>Enable the Google APIs for the services you plan to connect.</li>
                </ol>
              )}
              {oauthApp?.setup?.links.length ? (
                <ul className="oauth-setup-links">
                  {oauthApp.setup.links.map((link) => (
                    <li key={link.url}><a href={link.url} target="_blank" rel="noreferrer">{link.label}</a></li>
                  ))}
                </ul>
              ) : null}
              {oauthApp?.setup?.apis.length ? (
                <div>
                  <strong>Enable these APIs</strong>
                  <ul>{oauthApp.setup.apis.map((api) => <li key={api}>{api}</li>)}</ul>
                </div>
              ) : null}
              <div className="copy-value-row">
                <label htmlFor="google-redirect-uri">Redirect URI</label>
                <input id="google-redirect-uri" readOnly value={oauthApp?.redirect_uri ?? ""} />
                <button
                  className="text-button"
                  type="button"
                  onClick={() => void copyCatalogValue(oauthApp?.redirect_uri ?? "", "redirect")}
                >
                  {copiedValue === "redirect" ? "Copied" : "Copy"}
                </button>
              </div>
              <div className="copy-value-row">
                <label htmlFor="google-oauth-scopes">Requested scopes</label>
                <textarea id="google-oauth-scopes" readOnly value={oauthApp?.scopes.join(" ") ?? ""} />
                <button
                  className="text-button"
                  type="button"
                  onClick={() => void copyCatalogValue(oauthApp?.scopes.join(" ") ?? "", "scopes")}
                >
                  {copiedValue === "scopes" ? "Copied" : "Copy"}
                </button>
              </div>
              <form className="ingest-form" onSubmit={(event) => void saveOAuthApp(event)}>
                <div className="form-field">
                  <label htmlFor="google-oauth-client-id">OAuth client ID</label>
                  <input
                    id="google-oauth-client-id"
                    value={oauthClientId}
                    onChange={(event) => setOauthClientId(event.target.value)}
                    required
                    maxLength={512}
                  />
                </div>
                <div className="form-field">
                  <label htmlFor="google-oauth-client-secret">
                    {oauthApp?.has_secret ? "Replace client secret (optional)" : "Client secret"}
                  </label>
                  <input
                    id="google-oauth-client-secret"
                    type="password"
                    autoComplete="new-password"
                    value={oauthClientSecret}
                    onChange={(event) => setOauthClientSecret(event.target.value)}
                    required={!oauthApp?.has_secret}
                    maxLength={8192}
                    placeholder={oauthApp?.has_secret ? "Saved secret is never shown" : "Paste once; it will not be shown again"}
                  />
                </div>
                <button className="primary-button" disabled={busy || !oauthClientId.trim()}>
                  Save OAuth app
                </button>
                {oauthApp?.source === "console" ? (
                  <button className="text-button" type="button" disabled={busy} onClick={() => void deleteOAuthApp()}>
                    Remove console app
                  </button>
                ) : null}
              </form>
            </section>
          ) : null}
          {plugin.can_sync ? (
            <p className="connection-meta">
              Sync schedule and review controls are available in Advanced connector controls below.
            </p>
          ) : null}
          {plugin.auth_type !== "oauth2" && plugin.auth_type !== "none" ? (
            <button
              className="text-button"
              type="button"
              onClick={() => {
                setProvider(plugin.id);
                setAdvancedOpen(true);
                document.getElementById("saved-provider-connections")?.scrollIntoView({ behavior: "smooth", block: "center" });
              }}
            >
              Manage token connection
            </button>
          ) : null}
        </>
      );
    }
    if (card.kind === "bridge") {
      return (
        <>
          <p>Configure the developer app, connect an account, and review staged actions without placing credentials in environment files.</p>
          <button
            className="text-button"
            type="button"
            onClick={() => {
              setBridgeOpen(true);
              document.getElementById("bridge-connections")?.scrollIntoView({ behavior: "smooth", block: "start" });
            }}
          >
            Open {card.title} setup and staged actions
          </button>
        </>
      );
    }
    if (card.kind === "catalog" && card.app) {
      const server = card.server;
      return (
        <>
          <p>{card.app.url}</p>
          <a href={card.app.docs_url} target="_blank" rel="noreferrer">Provider setup documentation</a>
          {card.personalServer ? renderMcpPersonalConnections(card.personalServer) : null}
          {server ? (
            <>
              {canManageMcp ? (
                <>
                  <div className="app-catalog-card-actions">
                    <button className="text-button" disabled={busy || server.status !== "active"} onClick={() => void refreshMcpServer(server)}>
                      Refresh tools
                    </button>
                    <button className="text-button" disabled={busy || server.status !== "active"} onClick={() => void enableMcpTools(server, "read")}>
                      Turn on read tools
                    </button>
                    <button className="text-button" disabled={busy || server.status !== "active"} onClick={() => void enableMcpTools(server, "all")}>
                      Turn on all reviewed-safe tools
                    </button>
                  </div>
                  <ul className="connection-list">
                    {server.tools.map((tool) => (
                      <li className="connection-row" key={tool.id}>
                        <span className="connection-alias">{tool.name}</span>
                        <span className={`status-pill risk-${tool.risk}`}>{RISK_LABELS[tool.risk] ?? tool.risk}</span>
                        <span>{tool.status === "pending_review" ? "Pending review" : tool.status === "changed" ? "Changed — review" : tool.status}</span>
                        {tool.screening_flags?.length ? <span>Flagged: {tool.screening_flags.join(", ")}</span> : null}
                        <button
                          className="text-button"
                          disabled={busy}
                          onClick={() => void updateMcpTool(server, tool, { status: tool.status === "enabled" ? "disabled" : "enabled" })}
                        >
                          {tool.status === "enabled" ? "Disable" : tool.status === "changed" ? "Enable reviewed tool" : "Enable"}
                        </button>
                      </li>
                    ))}
                  </ul>
                </>
              ) : (
                <ul className="connection-list">
                  {server.tools.map((tool) => (
                    <li className="connection-row" key={tool.id}>
                      <span className="connection-alias">{tool.name}</span>
                      <span className={`status-pill risk-${tool.risk}`}>{RISK_LABELS[tool.risk] ?? tool.risk}</span>
                      <span>{tool.status === "pending_review" ? "Pending review" : tool.status === "changed" ? "Changed — review" : tool.status}</span>
                      {tool.screening_flags?.length ? <span>Flagged: {tool.screening_flags.join(", ")}</span> : null}
                    </li>
                  ))}
                </ul>
              )}
            </>
          ) : (
            <p className="connection-meta">
              {card.app.installed_server_id
                ? "This app is installed. An admin can review its tools in the server controls."
                : "First connection installs the provider server and starts its OAuth flow."}
            </p>
          )}
        </>
      );
    }
    if (card.kind === "custom" && card.plugin) {
      const plugin = card.plugin;
      return (
        <>
          <p>{plugin.description}</p>
          {["none", "token", "oauth"].includes(plugin.auth_type) ? (
            renderMcpPersonalConnections({
              id: plugin.id,
              plugin_id: plugin.id,
              name: plugin.name,
              auth_type: plugin.auth_type as McpServer["auth_type"],
            })
          ) : (
            (connections[plugin.id] ?? []).map((row) => {
              const health = connectionHealth(row);
              return (
                <div className="connection-row" key={row.id}>
                  <span className="connection-alias">{row.alias}</span>
                  <span className={`status-pill status-${health}`}>{healthLabel(health)}</span>
                  <button className="text-button" disabled={busy} onClick={() => void revoke(row)}>
                    Disconnect
                  </button>
                </div>
              );
            })
          )}
          {canManageMcp ? (
            <button
              className="text-button"
              onClick={() => {
                setProvider(plugin.id);
                setAdvancedOpen(true);
                document.getElementById("mcp-server-list")?.scrollIntoView({ behavior: "smooth", block: "center" });
              }}
            >
              Open custom server controls
            </button>
          ) : null}
        </>
      );
    }
    if (card.kind === "custom" && card.app) {
      const server = card.server;
      const personalServer = card.personalServer;
      return (
        <>
          <p>{server?.url ?? card.app.installed_server_url ?? card.app.url}</p>
          {personalServer ? renderMcpPersonalConnections(personalServer) : null}
          {canManageMcp && server ? (
            <button
              className="text-button"
              onClick={() => {
                setProvider(server.plugin_id);
                setAdvancedOpen(true);
                document.getElementById("mcp-server-list")?.scrollIntoView({ behavior: "smooth", block: "center" });
              }}
            >
              Open custom server controls
            </button>
          ) : null}
        </>
      );
    }
    if (card.kind === "custom" && card.server) {
      return (
        <>
          <p>{card.server.url}</p>
          <p>{card.server.tools.length} discovered tools. Review definitions before enabling them.</p>
          {renderMcpPersonalConnections(card.personalServer ?? card.server)}
          {canManageMcp ? (
            <button
              className="text-button"
              onClick={() => {
                setProvider(card.server!.plugin_id);
                setAdvancedOpen(true);
                document.getElementById("mcp-server-list")?.scrollIntoView({ behavior: "smooth", block: "center" });
              }}
            >
              Open custom server controls
            </button>
          ) : null}
        </>
      );
    }
    return (
      <>
        <p>Custom MCP servers use the existing secure import and per-tool review controls.</p>
        <button
          className="text-button"
          onClick={() => {
            setAdvancedOpen(true);
            document.getElementById("custom-mcp-form")?.scrollIntoView({ behavior: "smooth", block: "center" });
          }}
        >
          Open custom server form
        </button>
      </>
    );
  }

  return (
    <div className="apps-catalog-page ob-connections">
      <section className="apps-catalog panel-card" aria-label="App catalog">
        <div className="section-heading">
          <div>
            <h2>Connect an app</h2>
            <p>Browse apps, connect accounts, and keep every write under review.</p>
          </div>
          <label className="search-field">
            <Search size={17} aria-hidden="true" />
            <input
              type="search"
              aria-label="Search apps"
              placeholder="Search apps"
              value={catalogQuery}
              onChange={(event) => setCatalogQuery(event.target.value)}
            />
          </label>
        </div>
        <div className="tabs" role="group" aria-label="Filter apps">
          {([
            ["all", "All"],
            ["connected", "Connected"],
            ["attention", "Needs attention"],
          ] as const).map(([value, label]) => (
            <button
              key={value}
              type="button"
              className={catalogFilter === value ? "active" : ""}
              aria-pressed={catalogFilter === value}
              onClick={() => setCatalogFilter(value)}
            >
              {label}
            </button>
          ))}
        </div>
        {vaultStatus?.key_source === "file" ? (
          <p role="note" className="vault-backup-notice">
            Back up {vaultStatus.key_file_path}. Without it, saved connections can&apos;t be read.
          </p>
        ) : vaultStatus?.key_source === "none" ? (
          <p role="note" className="vault-backup-notice">Vault not configured. Saved connections cannot be protected until a vault key is set up.</p>
        ) : null}
        {catalogFilter === "all" ? (
          <>
            <AppCardSection
              title="Connected"
              cards={connectedApps}
              expandedApp={expandedApp}
              onToggle={(key) => setExpandedApp(expandedApp === key ? "" : key)}
              onAction={connectAppCard}
              actionLabel={cardButtonLabel}
              actionDisabled={cardActionDisabled}
              healthLabel={healthLabel}
              renderDetails={(card) => renderAppCardDetails(card)}
              empty="No connected apps yet."
            />
            <AppCardSection
              title="Available"
              cards={availableApps}
              expandedApp={expandedApp}
              onToggle={(key) => setExpandedApp(expandedApp === key ? "" : key)}
              onAction={connectAppCard}
              actionLabel={cardButtonLabel}
              actionDisabled={cardActionDisabled}
              healthLabel={healthLabel}
              renderDetails={(card) => renderAppCardDetails(card)}
              empty="No apps match your search."
            />
          </>
        ) : (
          <AppCardSection
            title={catalogFilter === "connected" ? "Connected" : "Needs attention"}
            cards={catalogFilter === "connected" ? connectedApps : attentionApps}
            expandedApp={expandedApp}
            onToggle={(key) => setExpandedApp(expandedApp === key ? "" : key)}
            onAction={connectAppCard}
            actionLabel={cardButtonLabel}
            actionDisabled={cardActionDisabled}
            healthLabel={healthLabel}
            renderDetails={(card) => renderAppCardDetails(card)}
            empty="No apps match this filter."
          />
        )}
      </section>
      <details
        className="connector-advanced"
        open={advancedOpen}
        onToggle={(event) => setAdvancedOpen(event.currentTarget.open)}
      >
        <summary>Advanced connector controls</summary>
        <div className="connector-advanced-content">
      {canManageMcp ? (
        <div className="panel-card" id="mcp-server-list">
          <h2>MCP servers</h2>
          <p>Import official remote MCP endpoints. Examples: GitHub https://api.githubcopilot.com/mcp/, Linear https://mcp.linear.app/mcp, and Notion https://mcp.notion.com/mcp — check the provider’s docs before connecting.</p>
          <form className="ingest-form" id="custom-mcp-form" onSubmit={createMcpServer}>
            <div className="form-field">
              <label htmlFor="mcp-server-name">Server name</label>
              <input id="mcp-server-name" value={mcpName} onChange={(event) => setMcpName(event.target.value)} required maxLength={80} />
            </div>
            <div className="form-field">
              <label htmlFor="mcp-server-slug">Slug</label>
              <input id="mcp-server-slug" value={mcpSlug} onChange={(event) => setMcpSlug(event.target.value)} required minLength={2} maxLength={31} pattern="[a-z][a-z0-9-]{1,30}" />
            </div>
            <div className="form-field">
              <label htmlFor="mcp-server-url">HTTPS MCP URL</label>
              <input id="mcp-server-url" type="url" value={mcpUrl} onChange={(event) => setMcpUrl(event.target.value)} required maxLength={500} pattern="https://.+" placeholder="https://provider.example/mcp" />
            </div>
            <div className="form-field">
              <label htmlFor="mcp-server-auth">Authentication</label>
              <select id="mcp-server-auth" value={mcpAuthType} onChange={(event) => setMcpAuthType(event.target.value as McpServer["auth_type"])}>
                <option value="token">Bearer token</option>
                <option value="oauth">OAuth (PKCE)</option>
                <option value="none">None</option>
              </select>
            </div>
            <button className="primary-button" disabled={busy}>Add MCP server</button>
          </form>
          {mcpAuthType === "oauth" ? <p>OAuth uses provider metadata and public PKCE registration. Providers without dynamic client registration need a manual-client-ID follow-up.</p> : null}
          {mcpServers.length ? (
            <ul className="connection-list">
              {mcpServers.map((server) => {
                const serverConnections = connections[server.plugin_id] ?? [];
                const activeConnection = serverConnections.find((row) => row.status === "active");
                const reconnectable = reconnectableConnections(server.plugin_id);
                const hasNonRevokedConnection = serverConnections.some((row) => row.status !== "revoked");
                const oauthActionLabel = reconnectable.length > 1
                  ? "Choose connection"
                  : reconnectable.length === 1
                    ? "Reconnect with OAuth"
                    : hasNonRevokedConnection
                      ? "Add another account"
                      : "Connect with OAuth";
                return (
                  <li key={server.id} className="connection-row">
                    <span className="connection-alias">{server.name}</span>
                    <span className="connection-meta">{server.url}</span>
                    <span className={`status-pill status-${server.status}`}>{server.status}</span>
                    {server.status === "active" ? (
                      <button className="text-button" disabled={busy} onClick={() => void updateMcpServer(server, "disabled")}>Disable server</button>
                    ) : (
                      <button className="text-button" disabled={busy} onClick={() => void updateMcpServer(server, "active")}>Enable server</button>
                    )}
                    {server.auth_type === "oauth" && mcpOAuthEnabled(server.plugin_id) ? (
                      <button
                        className="primary-button"
                        disabled={busy || !loadedConnectionLists.has(server.plugin_id)}
                        onClick={() => void connectMcpOAuthFromAdvanced(server)}
                      >
                        {oauthActionLabel}
                      </button>
                    ) : (
                      <span className="connection-meta">No authentication required; manage aliases in the app details.</span>
                    )}
                    <button className="text-button" disabled={busy || server.status !== "active" || !activeConnection} onClick={() => void refreshMcpServer(server)}>Refresh tools</button>
                    <ul className="connection-list">
                      {server.tools.map((tool) => (
                        <li key={tool.id} className="connection-row">
                          <span className="connection-alias">{tool.name}</span>
                          <span className={`status-pill risk-${tool.risk}`}>{RISK_LABELS[tool.risk] ?? tool.risk}</span>
                          <span className="connection-meta">
                            {tool.status === "pending_review" ? "Pending review" : tool.status === "changed" ? "Changed — review" : tool.status}
                          </span>
                          {tool.screening_flags?.length ? (
                            <span className="connection-meta">Flagged: {tool.screening_flags.join(", ")}</span>
                          ) : null}
                          <label>
                            Risk
                            <select aria-label={`Risk for ${tool.name}`} value={tool.risk} disabled={busy} onChange={(event) => void updateMcpTool(server, tool, { risk: event.target.value as McpServerTool["risk"] })}>
                              {(["read", "write", "destructive", "external-send"] as const).map((risk) => <option key={risk} value={risk}>{RISK_LABELS[risk]}</option>)}
                            </select>
                          </label>
                          {tool.status === "enabled" ? (
                            <button className="text-button" disabled={busy} onClick={() => void updateMcpTool(server, tool, { status: "disabled" })}>Disable {tool.name}</button>
                          ) : (
                            <button className="text-button" disabled={busy || server.status !== "active"} onClick={() => void updateMcpTool(server, tool, { status: "enabled" })}>
                              {tool.status === "changed" ? `Enable reviewed ${tool.name}` : `Enable ${tool.name}`}
                            </button>
                          )}
                        </li>
                      ))}
                    </ul>
                    <div className="app-catalog-card-actions">
                      <button
                        className="text-button"
                        disabled={busy || server.status !== "active"}
                        onClick={() => void enableMcpTools(server, "read")}
                      >
                        Turn on read tools
                      </button>
                      <button
                        className="text-button"
                        disabled={busy || server.status !== "active"}
                        onClick={() => void enableMcpTools(server, "all")}
                      >
                        Turn on all reviewed-safe tools
                      </button>
                    </div>
                    <button className="text-button" disabled={busy} onClick={() => void deleteMcpServer(server)}>Delete server</button>
                  </li>
                );
              })}
            </ul>
          ) : <p>No remote MCP servers imported.</p>}
        </div>
      ) : null}
      {canManageToolPolicies ? (
        <div className="panel-card">
          <h2>Tool rules</h2>
          <p>Rules apply before tools run, when writes are staged, and again at approval. Recipient domains restrict mail and other recipient-address lists.</p>
          <form className="ingest-form" onSubmit={createToolPolicy}>
            <div className="form-field">
              <label htmlFor="tool-policy-name">Rule name</label>
              <input id="tool-policy-name" value={policyName} onChange={(event) => setPolicyName(event.target.value)} required maxLength={80} />
            </div>
            <div className="form-field">
              <label htmlFor="tool-policy-pattern">Tool pattern</label>
              <input id="tool-policy-pattern" value={policyPattern} onChange={(event) => setPolicyPattern(event.target.value)} required maxLength={100} placeholder="GOOGLE_GMAIL_SEND_*" />
            </div>
            <div className="form-field">
              <label htmlFor="tool-policy-effect">Effect</label>
              <select id="tool-policy-effect" value={policyEffect} onChange={(event) => setPolicyEffect(event.target.value as ToolPolicy["effect"])}>
                <option value="deny">Deny</option>
                <option value="owner_admin_approval">Require owner/admin approval</option>
              </select>
            </div>
            <div className="form-field">
              <label htmlFor="tool-policy-domains">Allowed recipient domains</label>
              <input id="tool-policy-domains" value={policyDomains} onChange={(event) => setPolicyDomains(event.target.value)} placeholder="example.com, partner.org" />
            </div>
            <label className="checkbox-row">
              <input type="checkbox" checked={policyAgentKeysOnly} onChange={(event) => setPolicyAgentKeysOnly(event.target.checked)} />
              Apply to agent keys only
            </label>
            <button className="primary-button" disabled={busy}>Add tool rule</button>
          </form>
          {toolPolicies.length ? (
            <ul className="connection-list">
              {toolPolicies.map((policy) => (
                <li key={policy.id} className="connection-row">
                  <span className="connection-alias">{policy.name}</span>
                  <span className="connection-meta">{policy.tool_pattern}</span>
                  <span className={`status-pill status-${policy.enabled ? "active" : "disabled"}`}>
                    {policy.effect === "deny" ? "Deny" : "Owner/admin approval"}
                  </span>
                  <span className="connection-meta">
                    {policy.recipient_domains?.length ? `Recipients: ${policy.recipient_domains.join(", ")}` : "All arguments"}
                  </span>
                  <span className="connection-meta">{policy.applies_to === "agent_keys" ? "Agent keys only" : "All callers"}</span>
                  <button className="text-button" disabled={busy} onClick={() => void updateToolPolicy(policy, { enabled: !policy.enabled })}>
                    {policy.enabled ? "Disable rule" : "Enable rule"}
                  </button>
                  <button className="text-button" disabled={busy} onClick={() => void deleteToolPolicy(policy)}>Delete rule</button>
                </li>
              ))}
            </ul>
          ) : <p>No tool rules configured.</p>}
        </div>
      ) : null}
      <div className="panel-card">
        <h2>Content plugins</h2>
        <p>Static content plugin services are off until an owner or admin switches them on. Imported MCP tools remain unavailable until reviewed and enabled. Fetched documents go to the review queue, never straight into the Brain.</p>
        {failed ? <EmptyState icon={<TriangleAlert />} title="Plugins unavailable">The plugin list did not load. Nothing was changed.</EmptyState> : (
          <ul className="connection-list">
            {contentPlugins.map((plugin) => (
              <li key={plugin.id} className="connection-row">
                <span className="connection-alias">{plugin.name}</span>
                <span className="connection-meta">{plugin.description}</span>
                {plugin.services.map((service) => {
                  const tools = plugin.tools.filter((tool) =>
                    tool.handler === "http.request" && tool.service === service.id,
                  );
                  const connection = (connections[plugin.id] ?? [])[0];
                  return (
                    <div key={service.id} className="connection-meta">
                      <label>
                        <input type="checkbox" checked={service.enabled} disabled={busy} onChange={(event) => void toggle(plugin, service.id, event.target.checked)} />
                        {` ${plugin.name}: ${service.name}`}
                      </label>
                      {plugin.id === "google" && service.id === "proxy" ? (
                        <p className="connection-meta">Lets agents call any Google API path your connection’s scopes allow; writes still need approval.</p>
                      ) : null}
                      {service.enabled && tools.map((tool) => {
                        const schema = tool.input_schema;
                        const properties = (schema.properties ?? {}) as Record<string, Record<string, unknown>>;
                        const required = new Set(Array.isArray(schema.required) ? schema.required as string[] : []);
                        const values = toolValues[tool.name] ?? {};
                        return (
                          <section key={tool.name} className="panel-card">
                            <div className="section-heading">
                              <h3>{tool.name}</h3>
                              <span className={`status-pill risk-${tool.risk}`}>{RISK_LABELS[tool.risk] ?? tool.risk}</span>
                            </div>
                            <p>{tool.description}</p>
                            {connection ? (
                              <form className="ingest-form" onSubmit={(event) => void submitTool(event, tool, connection)}>
                                {Object.entries(properties).map(([key, property]) => {
                                  const type = property.type;
                                  const label = key.replaceAll("_", " ");
                                  const value = values[key];
                                  const requiredField = required.has(key);
                                  const maxLength = typeof property.maxLength === "number" ? property.maxLength : undefined;
                                  if (type === "boolean") {
                                    return (
                                      <label className="form-field" key={key}>
                                        <input type="checkbox" checked={value === true} onChange={(event) => updateToolValue(tool.name, key, event.target.checked)} />
                                        {label}
                                      </label>
                                    );
                                  }
                                  if (type === "integer") {
                                    return (
                                      <div className="form-field" key={key}>
                                        <label htmlFor={`${tool.name}-${key}`}>{label}</label>
                                        <input id={`${tool.name}-${key}`} type="number" step="1" min={property.minimum as number | undefined} max={property.maximum as number | undefined} required={requiredField} value={typeof value === "number" ? value : ""} onChange={(event) => updateToolValue(tool.name, key, event.target.value === "" ? undefined : Number(event.target.value))} />
                                      </div>
                                    );
                                  }
                                  if (type === "array") {
                                    return (
                                      <div className="form-field" key={key}>
                                        <label htmlFor={`${tool.name}-${key}`}>{label}</label>
                                        <input id={`${tool.name}-${key}`} required={requiredField} value={Array.isArray(value) ? value.join(", ") : ""} onChange={(event) => updateToolValue(tool.name, key, event.target.value.split(",").map((part) => part.trim()).filter(Boolean))} />
                                      </div>
                                    );
                                  }
                                  return (
                                    <div className="form-field" key={key}>
                                      <label htmlFor={`${tool.name}-${key}`}>{label}</label>
                                      {maxLength && maxLength > 500 ? (
                                        <textarea id={`${tool.name}-${key}`} maxLength={maxLength} required={requiredField} value={typeof value === "string" ? value : ""} onChange={(event) => updateToolValue(tool.name, key, event.target.value)} />
                                      ) : (
                                        <input id={`${tool.name}-${key}`} maxLength={maxLength} required={requiredField} value={typeof value === "string" ? value : ""} onChange={(event) => updateToolValue(tool.name, key, event.target.value)} />
                                      )}
                                    </div>
                                  );
                                })}
                                {tool.risk === "read" ? (
                                  <label className="form-field">
                                    <input type="checkbox" checked={captureResults[tool.name] ?? false} onChange={(event) => setCaptureResults((previous) => ({ ...previous, [tool.name]: event.target.checked }))} />
                                    Save as source for review
                                  </label>
                                ) : null}
                                <button className="primary-button" disabled={busy}>{tool.risk === "read" ? "Run" : "Stage for approval"}</button>
                              </form>
                            ) : <p>Connect this plugin to use its tools.</p>}
                            {toolResults[tool.name] ? (
                              <div>
                                <strong>Untrusted provider content</strong>
                                {toolResults[tool.name].screening?.flags.length ? (
                                  <p>Screening flags: {toolResults[tool.name].screening?.flags.join(", ")}</p>
                                ) : null}
                                <pre>{JSON.stringify(toolResults[tool.name].data, null, 2)}</pre>
                                {toolResults[tool.name].truncated ? <p>Result truncated.</p> : null}
                                {toolResults[tool.name].source_id ? <p>Saved for review: {toolResults[tool.name].source_id}</p> : null}
                              </div>
                            ) : null}
                          </section>
                        );
                      })}
                    </div>
                  );
                })}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="panel-card">
        <h2>Saved connections</h2>
        <p>Your provider accounts. Tokens are encrypted on the server, refreshed there when they expire, and never sent back to this page.</p>
        {!current ? (
          <EmptyState icon={<KeyRound />} title="No plugin switched on">Switch on a service above to connect an account.</EmptyState>
        ) : (
          <>
            <div className="form-field">
              <label htmlFor="connector-provider">Provider</label>
              <select id="connector-provider" value={current.id} onChange={(e) => { setProvider(e.target.value); setConnectionId(""); }}>
                {providerOptions.map((plugin) => <option key={plugin.id} value={plugin.id}>{plugin.name}</option>)}
              </select>
            </div>
            {current.auth_type === "oauth2" && current.id === "google" && !current.oauth_ready ? (
              <p>Complete the Google OAuth setup on its app card before connecting.</p>
            ) : null}
            {saved.length > 0 ? (
              <ul className="connection-list" id="saved-provider-connections">
                {saved.map((row) => {
                  const health = connectionHealth(row);
                  return (
                    <li key={row.id} className="connection-row">
                      <span className="connection-alias">{row.alias}</span>
                      <span className="connection-meta">{row.account_label || current.name}</span>
                      <span className={`status-pill status-${health}`}>{healthLabel(health)}</span>
                      {health !== "connected" && current.auth_type === "oauth2" ? (
                        <button className="text-button" disabled={busy} onClick={() => void connectOAuth(current, row.alias)}>
                          Reconnect
                        </button>
                      ) : null}
                      <button className="text-button" disabled={busy} onClick={() => void revoke(row)}>Disconnect</button>
                    </li>
                  );
                })}
              </ul>
            ) : null}
            {current.auth_type === "none" ? (
              <p>No authentication is required for this connection.</p>
            ) : current.auth_type === "oauth2" ? (
              current.oauth_ready ? (
                <div className="ingest-form">
                  <p>{`${current.name} asks for access to the services switched on above. Read and write services are separate switches.`}</p>
                  <button className="primary-button" disabled={busy} onClick={() => void connectOAuth()}>{`Connect ${current.name}`}</button>
                </div>
              ) : (
                <p>{`${current.name} needs an OAuth client configured on the server before you can connect.`}</p>
              )
            ) : (
              <form onSubmit={saveConnection} className="ingest-form">
                <div className="form-field">
                  <label htmlFor="connection-alias">Connection name</label>
                  <input id="connection-alias" value={alias} onChange={(e) => setAlias(e.target.value)} required pattern="[a-z0-9][a-z0-9_\-]{0,62}" />
                </div>
                <div className="form-field">
                  <label htmlFor="connection-token">Provider access token</label>
                  <input id="connection-token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} required placeholder="Read-only token, stored encrypted" />
                </div>
                <button className="primary-button" disabled={busy}>Save connection</button>
              </form>
            )}
          </>
        )}
      </div>

      {current?.can_sync ? (
        <div className="panel-card">
          <h2>Scheduled sync</h2>
          <p>The worker checks each synced service about every hour. New and changed items go to the review queue as sources with proposals; nothing becomes canonical until you approve it.</p>
          {currentJobs.length > 0 ? (
            <ul className="connection-list">
              {currentJobs.map((job) => (
                <li key={job.id} className="connection-row">
                  <span className="connection-alias">{current.services.find((service) => service.id === job.service)?.name ?? job.service}</span>
                  <span className="connection-meta">{`${job.items_synced} synced${job.last_run_at ? `, last ${shortDate(job.last_run_at)}` : ""}${job.last_error ? ` (${job.last_error})` : ""}`}</span>
                  <span className={`status-pill status-${job.status}`}>{SYNC_LABELS[job.status] ?? job.status}</span>
                  <button className="text-button" disabled={busy || job.status === "running"} onClick={() => void syncNow(job)}>Sync now</button>
                  {["calendar", "drive", "gmail"].includes(job.service) ? (
                    <>
                      <label className="connection-meta">
                        <input
                          type="checkbox"
                          aria-label={`Instant updates for ${current.services.find((service) => service.id === job.service)?.name ?? job.service}`}
                          checked={job.push?.status === "active"}
                          disabled={busy || (job.service === "gmail" && !current.gmail_push_ready)}
                          onChange={(event) => void instantUpdates(job, event.target.checked)}
                        />
                        Instant updates
                      </label>
                      {job.service === "gmail" && !current.gmail_push_ready ? (
                        <span className="connection-meta" title="Needs Pub/Sub setup">Needs Pub/Sub setup</span>
                      ) : null}
                      {job.push?.status === "error" ? <span className="connection-meta">Push needs attention</span> : null}
                    </>
                  ) : null}
                  <button className="text-button" disabled={busy} onClick={() => void stopSync(job)}>Stop</button>
                </li>
              ))}
            </ul>
          ) : null}
          {selected && chosenService ? (
            <form onSubmit={startSync} className="ingest-form">
              <div className="form-field">
                <label htmlFor="sync-service">Service</label>
                <select id="sync-service" value={chosenService.id} onChange={(e) => setSyncService(e.target.value)}>
                  {syncable.map((service) => <option key={service.id} value={service.id}>{service.name}</option>)}
                </select>
              </div>
              <button className="primary-button" disabled={busy}>Start syncing</button>
            </form>
          ) : (
            <p>{`Connect ${current.name} to start syncing.`}</p>
          )}
        </div>
      ) : null}

      {current?.id.startsWith("mcp-") ? null : <div className="panel-card">
        <h2>Ingest from a provider</h2>
        <p>Fetch one document through a saved connection, or with a one-time token that is used for this read only, and bring it into the review queue.</p>
        <form onSubmit={ingest} className="ingest-form">
          {saved.length > 0 ? (
            <div className="form-field">
              <label htmlFor="connector-connection">Connection</label>
              <select id="connector-connection" value={selected?.id ?? ""} onChange={(e) => setConnectionId(e.target.value)}>
                {saved.map((row) => <option key={row.id} value={row.id}>{`${current?.name}: ${row.alias}`}</option>)}
              </select>
            </div>
          ) : (
            <div className="form-field">
              <label htmlFor="connector-token">One-time access token</label>
              <input id="connector-token" type="password" autoComplete="off" value={oneTimeToken} onChange={(e) => setOneTimeToken(e.target.value)} required disabled={!current} placeholder="Used for this read only, not stored" />
            </div>
          )}
          <div className="form-field">
            <label htmlFor="connector-doc">Document ID</label>
            <input id="connector-doc" value={documentId} onChange={(e) => setDocumentId(e.target.value)} required placeholder="Drive file id / Notion page id / owner/repo/issues/1" />
          </div>
          {current && !current.can_ingest ? <p>{`${current.name} syncs on a schedule instead of one document at a time.`}</p> : null}
          <button className="primary-button" disabled={busy || !current || !current.can_ingest || (!selected && !oneTimeToken)}>{busy ? "Working…" : "Fetch & ingest for review"}</button>
        </form>
      </div>}

      <div className="panel-card">
        <h2>Last tool calls</h2>
        {toolCalls.length ? (
          <ul className="connection-list">
            {toolCalls.slice(0, 10).map((call) => (
              <li key={call.id} className="connection-row">
                <span className="connection-alias">{call.tool_name}</span>
                <span className={`status-pill status-${call.status}`}>{call.status}</span>
                <time className="connection-meta" dateTime={call.created_at}>{timeAgo(call.created_at)}</time>
              </li>
          ))}
        </ul>
        ) : <p>No tool calls recorded yet.</p>}
      </div>
        </div>
      </details>
      <details
        className="bridge-app-controls panel-card"
        id="bridge-connections"
        open={bridgeOpen}
        onToggle={(event) => setBridgeOpen(event.currentTarget.open)}
      >
        <summary>LinkedIn &amp; X developer apps, connections, and staged actions</summary>
        <ConnectionsView
          key={bridgeToolkit}
          demo={demo}
          initialToolkit={bridgeToolkit}
          onChanged={onChanged}
          onNotice={onNotice}
          onError={onError}
        />
      </details>
    </div>
  );
}

function isSwitchedOn(plugin: Plugin) {
  return plugin.enabled && plugin.services.some((service) => service.enabled);
}

const RISK_LABELS: Record<string, string> = {
  read: "Read",
  write: "Write",
  destructive: "Destructive",
  "external-send": "Sends externally",
};

function approveLabel(action: StagedAction) {
  if (action.risk === "destructive") return "Approve & run";
  if (action.risk === "write") return "Approve & save";
  return "Approve & publish";
}

const TOOL_LABELS: Record<string, string> = {
  X_CREATE_POST: "Create a post (X)",
  X_DELETE_POST: "Delete a post (X)",
  LINKEDIN_CREATE_POST: "Create a LinkedIn post",
};

const SCOPE_PRESETS: Record<string, string> = {
  x: "tweet.read tweet.write users.read offline.access",
  linkedin: "openid profile w_member_social",
};

export function ConnectionsView({ demo, initialToolkit = "x", onChanged, onNotice, onError }: { demo: boolean; initialToolkit?: string; onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void }) {
  const client = useBrainClient();
  const [accounts, setAccounts] = useState<ConnectedAccount[]>([]);
  const [actions, setActions] = useState<StagedAction[]>([]);
  const [stageTools, setStageTools] = useState<(PluginTool & { plugin: string })[]>([]);
  const [toolkit, setToolkit] = useState(initialToolkit);
  const [alias, setAlias] = useState(initialToolkit === "linkedin" ? "personal-linkedin" : "personal-x");
  const [stageTool, setStageTool] = useState("X_CREATE_POST");
  const [stageAlias, setStageAlias] = useState("");
  const [stageText, setStageText] = useState("");
  const [appToolkit, setAppToolkit] = useState(initialToolkit);
  const [appEnv, setAppEnv] = useState("production");
  const [appClientId, setAppClientId] = useState("");
  const [appSecret, setAppSecret] = useState("");
  const [appScopes, setAppScopes] = useState(SCOPE_PRESETS[initialToolkit] ?? SCOPE_PRESETS.x);
  const [orgScope, setOrgScope] = useState(false);
  const [redirectUri, setRedirectUri] = useState("");
  const [copied, setCopied] = useState(false);
  const [decisionError, setDecisionError] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    try {
      // Tools come from the plugin registry: only enabled services, never reads.
      const plugins = await client.plugins();
      setStageTools(plugins.filter((plugin) => plugin.enabled && plugin.auth_type === "bridge").flatMap((plugin) =>
        plugin.tools
          .filter((tool) => tool.risk !== "read" && plugin.services.some((service) => service.enabled && service.id === tool.service))
          .map((tool) => ({ ...tool, plugin: plugin.name })),
      ));
    } catch {
      setStageTools([]);
    }
    try {
      const [accountRows, actionRows, config] = await Promise.all([
        client.connectedAccounts(),
        client.stagedActions(),
        client.appConfig(),
      ]);
      setAccounts(accountRows);
      setActions(actionRows);
      setRedirectUri(config.redirect_uri);
      if (!stageAlias && accountRows.length) setStageAlias(accountRows[0].alias);
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, [client, stageAlias]);

  useEffect(() => {
    // The bridge redirects the browser here after the provider round-trip:
    // ?session_uri= to redeem, or ?error= with the structured reason.
    const params = new URLSearchParams(window.location.search);
    const flowError = params.get("error");
    if (flowError) {
      const existing = params.get("existing_alias") ?? "";
      window.history.replaceState(null, "", `${window.location.pathname}${window.location.hash}`);
      queueMicrotask(() => {
        if (flowError === "ACCOUNT_ALREADY_CONNECTED_AS_ALIAS") {
          onError(`That account is already connected as ${existing || "another alias"}. Rename or remove it, then try again.`);
        } else {
          onError(`The connection could not be completed (${flowError}).`);
        }
        void load();
      });
      return;
    }
    const sessionUri = params.get("session_uri");
    if (!sessionUri) {
      // Deferred so the effect body never reaches setState synchronously.
      queueMicrotask(() => void load());
      return;
    }
    params.delete("session_uri");
    const search = params.toString();
    window.history.replaceState(null, "", `${window.location.pathname}${search ? `?${search}` : ""}${window.location.hash}`);
    client
      .verifyOAuthSession(sessionUri)
      .then(() => onNotice("Account connected. It is ready for staged actions."))
      .catch((requestError) => onError(requestError instanceof Error ? requestError.message : "Could not verify the connection."))
      .finally(() => void load());
  }, [client, load, onError, onNotice]);

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    try {
      const start = await client.startConnectionLink(toolkit, alias);
      window.location.assign(start.authorization_url);
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Could not start the connection.");
      setBusy(false);
    }
  }

  async function stage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    try {
      await client.stageAction(chosenTool?.name ?? stageTool, stageAlias, { text: stageText });
      onNotice("Staged for approval. Nothing was published yet.");
      setStageText("");
      await load();
      await onChanged();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Could not stage the action.");
    } finally {
      setBusy(false);
    }
  }

  async function decide(action: StagedAction, approve: boolean) {
    if (demo || busy) return;
    setDecisionError("");
    onNotice("");
    setBusy(true);
    try {
      const updated = approve ? await client.approveStagedAction(action.id, action.payload_sha256) : await client.rejectStagedAction(action.id);
      if (approve && updated.status === "EXECUTED") {
        onNotice(updated.result_urn ? `Published. Recorded ${updated.result_urn}.` : "Approved and executed.");
      } else if (!approve && updated.status === "REJECTED") {
        onNotice("Rejected. Nothing was published.");
      } else {
        setDecisionError(`Action status: ${updated.status}. ${approve ? "Publication" : "Rejection"} not confirmed.`);
      }
      await load();
      await onChanged();
    } catch (requestError) {
      setDecisionError(requestError instanceof Error ? requestError.message : "The decision could not be recorded.");
    } finally {
      setBusy(false);
    }
  }

  const chosenTool = stageTools.find((tool) => tool.name === stageTool) ?? stageTools[0];

  async function copyRedirect() {
    setCopied(false);
    try {
      await navigator.clipboard.writeText(redirectUri);
      setCopied(true);
    } catch {
      onError("Copy failed. Select the URL and copy it manually.");
    }
  }

  async function saveApp(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    try {
      const composed = appScopes + (orgScope ? " w_organization_social" : "");
      await client.setAppCredentials(appToolkit, appClientId, appSecret || null, appEnv, composed.trim() || null);
      onNotice("App credentials saved. Connect account now runs through your own app.");
      setAppSecret("");
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "The app credentials could not be saved.");
    } finally {
      setBusy(false);
    }
  }

  async function rename(account: ConnectedAccount, next: string) {
    try {
      await client.renameConnection(account.connected_account_id, next);
      onNotice("Alias updated.");
      await load();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "The alias could not be changed.");
    }
  }

  return (
    <div className="ob-connections">
      <div className="panel-card">
        <h2>Connected accounts</h2>
        <p>Accounts your agents can act through. Credentials stay inside the broker and never reach this page.</p>
        {failed ? <EmptyState icon={<TriangleAlert />} title="Connections unavailable">The account broker did not answer. Nothing was changed.</EmptyState> : accounts.length === 0 ? (
          <EmptyState icon={<KeyRound />} title="No connected accounts">Connect a LinkedIn or X account to stage actions through it.</EmptyState>
        ) : (
          <ul className="connection-list">
            {accounts.map((account) => (
              <li key={account.connected_account_id} className="connection-row">
                <span className="connection-alias">{account.alias}</span>
                <span className="connection-meta">{account.toolkit_slug} · {account.display_name || account.provider_account_id}</span>
                <span className={`status-pill status-${account.status.toLowerCase()}`}>{account.status}</span>
                <RenameField initial={account.alias} onSave={(next) => rename(account, next)} />
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="panel-card">
        <h2>Connect an account</h2>
        <form onSubmit={connect} className="ingest-form">
          <div className="form-field">
            <label htmlFor="connect-toolkit">Toolkit</label>
            <select id="connect-toolkit" value={toolkit} onChange={(e) => setToolkit(e.target.value)}>
              <option value="x">X</option>
              <option value="linkedin">LinkedIn</option>
            </select>
          </div>
          <div className="form-field">
            <label htmlFor="connect-alias">Alias</label>
            <input id="connect-alias" value={alias} onChange={(e) => setAlias(e.target.value)} required placeholder="personal-x" />
          </div>
          <button className="primary-button" disabled={busy}>{busy ? "Opening the provider…" : "Connect account"}</button>
        </form>
      </div>

      <div className="panel-card">
        <h2>Staged actions</h2>
        <p>{demo ? "Sample actions only. Publishing and rejection are disabled in the demo." : "Changes wait here for your approval before publication."}</p>
        {decisionError && <p role="alert" className="inline-error">{decisionError}</p>}
        {actions.length === 0 ? (
          <EmptyState icon={<ShieldCheck />} title="Nothing staged">Stage an action from Connectors to wait for approval.</EmptyState>
        ) : (
          <ul className="connection-list">
            {actions.map((action) => (
              <li key={action.id} className="connection-row">
                <span className="connection-alias" title={action.tool_name}>{TOOL_LABELS[action.tool_name] ?? action.tool_name}</span>
                <span className="connection-meta">{action.account_alias}{typeof action.payload.text === "string" ? ` · ${action.payload.text}` : ""}</span>
                {action.created_by_kind === "token" ? <span className="connection-meta">Staged by an agent key</span> : null}
                {action.risk ? <span className={`status-pill risk-${action.risk}`}>{RISK_LABELS[action.risk] ?? action.risk}</span> : null}
                <span className={`status-pill status-${action.status.toLowerCase()}`}>{action.status}</span>
                {action.connection_id ? <pre>{JSON.stringify(action.payload, null, 2)}</pre> : null}
                {action.status === "UNKNOWN" ? <p>Outcome unknown — check the provider before retrying</p> : null}
                {action.result_urn ? <span className="connection-meta">{action.result_urn}</span> : null}
                {action.status === "PENDING" ? (
                  <>
                    <button className="primary-button" disabled={busy || demo} onClick={() => decide(action, true)}>{approveLabel(action)}</button>
                    <button className="text-button" disabled={busy || demo} onClick={() => decide(action, false)}>Reject</button>
                  </>
                ) : null}
              </li>
            ))}
          </ul>
        )}
        <form onSubmit={stage} className="ingest-form">
          <div className="form-field">
            <label htmlFor="stage-tool">Tool</label>
            <select id="stage-tool" value={chosenTool?.name ?? ""} onChange={(e) => setStageTool(e.target.value)} disabled={!stageTools.length}>
              {stageTools.map((tool) => (
                <option key={tool.name} value={tool.name}>{TOOL_LABELS[tool.name] ?? `${tool.description} (${tool.plugin})`}</option>
              ))}
            </select>
            <p className="connection-meta">{stageTools.length ? `${stageTools.length} tools from enabled plugins. Each one waits here for approval before it runs.` : "No posting plugin is switched on. An owner or admin can enable one."}</p>
          </div>
          <div className="form-field">
            <label htmlFor="stage-alias">Account</label>
            <select id="stage-alias" value={stageAlias} onChange={(e) => setStageAlias(e.target.value)}>
              {accounts.map((account) => (
                <option key={account.connected_account_id} value={account.alias}>{account.alias}</option>
              ))}
            </select>
          </div>
          <div className="form-field">
            <label htmlFor="stage-text">Text</label>
            <input id="stage-text" value={stageText} onChange={(e) => setStageText(e.target.value)} required placeholder="Post text" />
          </div>
          <button className="primary-button" disabled={busy || !stageAlias || !chosenTool}>{busy ? "Staging…" : "Stage for approval"}</button>
        </form>
      </div>

      <div className="panel-card">
        <h2>Developer app credentials</h2>
        <p>
          Use your own X or LinkedIn developer app so your agents act through your real account.
          The client secret goes straight into the broker's encrypted vault and never returns.
        </p>
        <form onSubmit={saveApp} className="ingest-form">
          <div className="form-field">
            <label htmlFor="app-toolkit">Toolkit</label>
            <select id="app-toolkit" value={appToolkit} onChange={(e) => {
              setAppToolkit(e.target.value);
              setAppScopes(SCOPE_PRESETS[e.target.value] ?? "");
              setOrgScope(false);
            }}>
              <option value="x">X</option>
              <option value="linkedin">LinkedIn</option>
            </select>
          </div>
          <div className="form-field">
            <label htmlFor="app-env">Environment</label>
            <select id="app-env" value={appEnv} onChange={(e) => setAppEnv(e.target.value)}>
              <option value="production">Production (real provider)</option>
              <option value="sandbox">Sandbox (test provider)</option>
            </select>
          </div>
          <div className="form-field">
            <label htmlFor="app-client-id">Client ID</label>
            <input id="app-client-id" value={appClientId} onChange={(e) => setAppClientId(e.target.value)} required placeholder="OAuth client id from your developer portal" />
            <p className="connection-meta">
              From your developer portal. X: console.x.com, your app, Keys and tokens. LinkedIn: developer.linkedin.com, your app, Auth.
              Connect account cannot run through your app without it.
            </p>
          </div>
          <div className="form-field">
            <label htmlFor="app-secret">Client secret</label>
            <input id="app-secret" type="password" value={appSecret} onChange={(e) => setAppSecret(e.target.value)} placeholder="OAuth client secret (stored encrypted)" />
            <p className="connection-meta">From the same screen. Leave empty for a public (PKCE-only) client. Stored encrypted, never returned.</p>
          </div>
          <div className="form-field">
            <label htmlFor="app-scopes">Scopes</label>
            <input id="app-scopes" value={appScopes} onChange={(e) => setAppScopes(e.target.value)} placeholder="Scopes to request at sign-in" />
            <p className="connection-meta">
              The connect request asks for exactly these scopes. Remove any you do not need. An unapproved scope can make LinkedIn refuse the whole authorization.
            </p>
          </div>
          {appToolkit === "linkedin" ? (
            <label className="connection-row">
              <input type="checkbox" checked={orgScope} onChange={(e) => setOrgScope(e.target.checked)} />
              <span className="connection-meta">Include w_organization_social for company pages. LinkedIn only grants it after Community Management approval.</span>
            </label>
          ) : (
            <p className="connection-meta">
              Everything your Brain does today runs on OAuth alone. An Application Bearer Token is only needed for app-only tools such as search and compliance, which are not enabled.
            </p>
          )}
          <div className="form-field">
            <label htmlFor="app-redirect">Redirect URL</label>
            <input id="app-redirect" readOnly value={redirectUri} placeholder="Broker callback URL" />
          </div>
          <button className="secondary-button" type="button" disabled={!redirectUri} onClick={copyRedirect}>{copied ? "Copied" : "Copy"}</button>
          <p className="connection-meta">
            Add this URL to your app's OAuth allow list. X calls it Callback URI. LinkedIn lists it under Authorized redirect URLs.
          </p>
          <button className="primary-button" disabled={busy}>{busy ? "Saving…" : "Save app credentials"}</button>
        </form>
      </div>
    </div>
  );
}

function RenameField({ initial, onSave }: { initial: string; onSave: (next: string) => Promise<void> }) {
  const [value, setValue] = useState(initial);
  if (value === initial) return null;
  return (
    <>
      <input aria-label="New alias" value={value} onChange={(e) => setValue(e.target.value)} />
      <button className="text-button" onClick={() => void onSave(value)}>Save alias</button>
    </>
  );
}

const AGENT_READ_SCOPES = KNOWN_SCOPES.filter(scope => scope.endsWith(":read") || scope === "brain:ask");
type ToolAccessConnection = { plugin: Plugin; connection: PluginConnection };

function agentTokenStatus(token: AgentToken): "active" | "revoked" | "expired" {
  if (token.revoked_at) return "revoked";
  if (token.expires_at && Date.parse(token.expires_at) <= Date.now()) return "expired";
  return "active";
}

function readableCeiling(token: AgentToken): string {
  type Sensitivity = NonNullable<AgentToken["max_sensitivity"]>;
  const roleCeiling: Sensitivity = token.role === "owner" || token.role === "admin" ? "private" : "internal";
  const rank: Record<Sensitivity, number> = { public: 0, internal: 1, private: 2 };
  const ceiling: Sensitivity = token.max_sensitivity ?? roleCeiling;
  const effectiveCeiling = rank[ceiling] <= rank[roleCeiling] ? ceiling : roleCeiling;
  return effectiveCeiling[0].toUpperCase() + effectiveCeiling.slice(1);
}

export function AgentAccessView({
  onNotice,
  onError,
}: {
  onNotice: (value: string) => void;
  onError: (value: string) => void;
}) {
  const client = useBrainClient();
  const [workspaceSlug, setWorkspaceSlug] = useState("");
  const [tokens, setTokens] = useState<AgentToken[]>([]);
  const [canManageTrust, setCanManageTrust] = useState(false);
  const [activity, setActivity] = useState<AgentActivity[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("");
  const [ceiling, setCeiling] = useState<"public" | "internal" | "private" | "role">("public");
  const [canAddNotes, setCanAddNotes] = useState(false);
  const [canStageTools, setCanStageTools] = useState(false);
  const [canRestrictLegacyReadAccess, setCanRestrictLegacyReadAccess] = useState(false);
  const [expiry, setExpiry] = useState("2160");
  const [actorInput, setActorInput] = useState("");
  const [actorFilter, setActorFilter] = useState("");
  const [confirming, setConfirming] = useState<AgentToken | null>(null);
  const [issuedToken, setIssuedToken] = useState<{ name: string; principal: string } | null>(null);
  const [copyState, setCopyState] = useState("");
  const [toolConnections, setToolConnections] = useState<ToolAccessConnection[]>([]);
  const [toolGrants, setToolGrants] = useState<ToolGrant[]>([]);
  const [selectedToolConnections, setSelectedToolConnections] = useState<Record<string, string>>({});
  const [selectedToolNames, setSelectedToolNames] = useState<Record<string, string[]>>({});

  const load = useCallback((filter = actorFilter) => {
    return Promise.resolve()
      .then(() => client.workspaces())
      .then(workspaces => {
        if (workspaces.length !== 1) {
          setWorkspaceSlug("");
          throw new Error(
            workspaces.length
              ? "Select the active workspace before managing agent keys."
              : "No active workspace is available for agent keys.",
          );
        }
        const slug = workspaces[0].slug;
        const workspaceId = workspaces[0].id;
        setWorkspaceSlug(slug);
        return Promise.all([
          client.me().catch(() => null),
          client.agentTokens(slug),
          client.agentActivity(filter || undefined, 100),
          client.plugins(),
          client.toolGrants(),
        ] as const).then((results) => ({ workspaceId, results }));
      })
      .then(async ({ workspaceId, results: [identity, listedTokens, events, pluginRows, grants] }) => {
        const canManageWorkspace = Boolean(identity?.user && identity.memberships.some(membership => {
          if (typeof membership !== "object" || membership === null) return false;
          const row = membership as { workspace_id?: unknown; role?: unknown };
          return row.workspace_id === workspaceId &&
            (row.role === "owner" || row.role === "admin");
        }));
        setCanManageTrust(canManageWorkspace);
        setCanRestrictLegacyReadAccess(canManageWorkspace);
        const connectionGroups = await Promise.all(
          pluginRows.filter(plugin => plugin.enabled).map(async plugin => {
            try {
              return (await client.pluginConnections(plugin.id))
                .filter(connection => connection.status === "active")
                .map(connection => ({ plugin, connection }));
            } catch {
              return [];
            }
          }),
        );
        setTokens(listedTokens);
        setActivity(events);
        setToolConnections(connectionGroups.flat());
        setToolGrants(grants);
      })
      .catch((requestError: unknown) => {
        onError(requestError instanceof Error ? requestError.message : "Agent access could not be loaded.");
      })
      .finally(() => setLoading(false));
  }, [actorFilter, client, onError]);

  useEffect(() => {
    void load();
  }, [load]);

  async function createToken(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!workspaceSlug) {
      onError("No active workspace is available for agent keys.");
      return;
    }
    setBusy(true);
    try {
      const scopes: string[] = [...AGENT_READ_SCOPES];
      scopes.push("tools:run");
      if (canAddNotes) scopes.push("sources:write");
      if (canStageTools) scopes.push("reviews:write");
      const created = await client.createAgentToken({
        name: name.trim(),
        role: "member",
        scopes,
        max_sensitivity: ceiling === "role" ? null : ceiling,
        ...(expiry === "never" ? {} : { expires_in_hours: Number(expiry) }),
      }, workspaceSlug);
      setIssuedToken({ name: created.name, principal: created.principal });
      setName("");
      onNotice("Agent key created. Copy it now; it cannot be shown again.");
      await load();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Agent key could not be created.");
    } finally {
      setBusy(false);
    }
  }

  async function saveToolGrant(token: AgentToken) {
    const connectionId =
      selectedToolConnections[token.id] || toolConnections[0]?.connection.id || "";
    const selected = toolConnections.find(item => item.connection.id === connectionId);
    const tools = selectedToolNames[token.id] ?? [];
    if (!selected || tools.length === 0) return;
    if (!token.scopes.includes("tools:run")) {
      onError("This key needs the tools:run scope before it can use granted tools.");
      return;
    }
    const selectedWrite = tools.some(name =>
      selected.plugin.tools.find(tool => tool.name === name)?.risk !== "read",
    );
    if (selectedWrite && !token.scopes.includes("reviews:write")) {
      onError("This key needs reviews:write to stage write tools; the connection owner still approves.");
      return;
    }
    setBusy(true);
    try {
      await client.createToolGrant(token.id, connectionId, tools);
      onNotice(`Granted ${tools.length} tool${tools.length === 1 ? "" : "s"} to ${token.name || token.principal_preview}.`);
      setSelectedToolNames(previous => ({ ...previous, [token.id]: [] }));
      await load();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Tool access could not be granted.");
    } finally {
      setBusy(false);
    }
  }

  async function revokeToolGrant(grant: ToolGrant) {
    setBusy(true);
    try {
      await client.revokeToolGrant(grant.id);
      onNotice(`Revoked ${grant.tool_name} access for ${grant.credential_name}.`);
      await load();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Tool access could not be revoked.");
    } finally {
      setBusy(false);
    }
  }

  async function revokeToken() {
    if (!confirming) return;
    if (!workspaceSlug) {
      onError("No active workspace is available for agent keys.");
      return;
    }
    setBusy(true);
    try {
      await client.revokeAgentToken(confirming.id, workspaceSlug);
      onNotice(`${confirming.name || confirming.principal_preview} was revoked.`);
      setConfirming(null);
      await load();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Agent key could not be revoked.");
    } finally {
      setBusy(false);
    }
  }

  async function restrictLegacyReadAccess(token: AgentToken) {
    if (!workspaceSlug) {
      onError("No active workspace is available for agent keys.");
      return;
    }
    setBusy(true);
    try {
      await client.restrictAgentTokenReadAccess(token.id, workspaceSlug);
      onNotice(`${token.name || token.principal_preview} is restricted to its scopes.`);
      await load();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Legacy read access could not be restricted.");
    } finally {
      setBusy(false);
    }
  }

  async function updateTrust(token: AgentToken, trusted: boolean) {
    if (!workspaceSlug) return;
    setBusy(true);
    try {
      await client.setAgentTrusted(token.id, trusted, workspaceSlug);
      onNotice(`${token.name || token.principal_preview} is ${trusted ? "trusted" : "untrusted"} for capture approval.`);
      await load();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Key trust could not be updated.");
    } finally {
      setBusy(false);
    }
  }

  async function copyText(value: string, label: string) {
    setCopyState("");
    try {
      await navigator.clipboard.writeText(value);
      setCopyState(`${label} copied`);
    } catch {
      onError(`Copy failed. Select the ${label.toLowerCase()} and copy it manually.`);
    }
  }

  const mcpConfig = issuedToken
    ? JSON.stringify({
        mcpServers: {
          "open-brain": {
            url: mcpServerUrl(),
            headers: { Authorization: `Bearer ${issuedToken.principal}` },
          },
        },
      }, null, 2)
    : "";

  return (
    <div className="agent-access-page">
      <section className="panel-card">
        <div className="card-heading">
          <div>
            <h2>Agent keys</h2>
            <p className="section-sub">Keys are shown only once. Each key can read no more than its role and privacy ceiling allow.</p>
          </div>
          <Badge tone="neutral">{tokens.length} total</Badge>
        </div>
        {loading ? <p role="status">Loading agent keys…</p> : tokens.length ? (
          <ul className="connection-list">
            {tokens.map(token => {
              const state = agentTokenStatus(token);
              const scopes = token.scopes.length ? token.scopes.join(", ") : token.scope || "All operation scopes";
              return (
                <li className="connection-row agent-key-row" key={token.id}>
                  <div className="agent-key-heading">
                    <strong>{token.name || token.principal_preview}</strong>
                    <span className={`status-pill status-${state}`}>{state}</span>
                  </div>
                  <small className="connection-meta">{token.principal_preview}</small>
                  <div className="agent-key-details">
                    <span><strong>Role</strong> {token.role}</span>
                    <span><strong>Privacy ceiling</strong> {readableCeiling(token)}</span>
                    <span><strong>Scopes</strong> {scopes}</span>
                    <span><strong>Last used</strong> {token.last_used_at ? new Date(token.last_used_at).toLocaleString() : "Never"}</span>
                    <span><strong>Expires</strong> {token.expires_at ? new Date(token.expires_at).toLocaleDateString() : "Never"}</span>
                  </div>
                  {canRestrictLegacyReadAccess && token.kind === "api_key" && token.legacy_read_access && (
                    <div className="agent-key-legacy-read">
                      <Badge tone="warning" size="sm">Broad read (legacy)</Badge>
                      <p className="connection-meta">
                        This existing key keeps broad REST read access until you restrict it.
                      </p>
                      <button
                        className="text-button"
                        type="button"
                        disabled={busy}
                        onClick={() => void restrictLegacyReadAccess(token)}
                      >
                        Restrict to its scopes
                      </button>
                    </div>
                  )}
                  {canManageTrust && state === "active" && token.kind === "api_key" && (
                    <label className="toggle-row agent-trust-toggle">
                      <span>
                        <strong>Trusted</strong>
                        <small>Eligible captures from this key may auto-approve in Trusted keys mode.</small>
                      </span>
                      <input
                        type="checkbox"
                        aria-label={`Trusted ${token.name || token.principal_preview}`}
                        checked={token.trusted}
                        disabled={busy}
                        onChange={event => void updateTrust(token, event.target.checked)}
                      />
                    </label>
                  )}
                  {state === "active" && token.kind === "api_key" && (() => {
                    const selectedId =
                      selectedToolConnections[token.id] && toolConnections.some(item => item.connection.id === selectedToolConnections[token.id])
                        ? selectedToolConnections[token.id]
                        : toolConnections[0]?.connection.id ?? "";
                    const selected = toolConnections.find(item => item.connection.id === selectedId);
                    const choices = selected
                      ? selected.plugin.tools.filter(tool =>
                        tool.handler === "http.request" &&
                        selected.plugin.services.some(service => service.id === tool.service && service.enabled),
                      )
                      : [];
                    const chosenNames = selectedToolNames[token.id] ?? [];
                    const currentGrants = toolGrants.filter(grant =>
                      grant.credential_id === token.id && grant.revoked_at === null,
                    );
                    return (
                      <div className="agent-tool-access">
                        <h3>Tool access</h3>
                        {!token.scopes.includes("tools:run") && (
                          <p className="connection-meta">This key needs tools:run to use granted provider tools. Create a new key to add this scope.</p>
                        )}
                        {toolConnections.length === 0 ? (
                          <p className="connection-meta">Connect an active provider account before granting tool access.</p>
                        ) : (
                          <>
                            <div className="form-field">
                              <label htmlFor={`tool-access-connection-${token.id}`}>Provider connection</label>
                              <select
                                id={`tool-access-connection-${token.id}`}
                                value={selectedId}
                                onChange={event => {
                                  setSelectedToolConnections(previous => ({ ...previous, [token.id]: event.target.value }));
                                  setSelectedToolNames(previous => ({ ...previous, [token.id]: [] }));
                                }}
                              >
                                {toolConnections.map(item => (
                                  <option key={item.connection.id} value={item.connection.id}>
                                    {item.plugin.name} · {item.connection.alias}
                                  </option>
                                ))}
                              </select>
                            </div>
                            {selected && (
                              <fieldset className="agent-tool-checklist">
                                <legend>{selected.plugin.name} tools</legend>
                                {choices.length ? choices.map(tool => {
                                  const requiresStageScope = tool.risk !== "read" && !token.scopes.includes("reviews:write");
                                  return (
                                    <label className="connection-row" key={tool.name}>
                                      <input
                                        type="checkbox"
                                        aria-label={`Grant ${tool.name} to ${token.name || token.principal_preview}`}
                                        checked={chosenNames.includes(tool.name)}
                                        disabled={!token.scopes.includes("tools:run") || requiresStageScope}
                                        onChange={event => setSelectedToolNames(previous => {
                                          const current = previous[token.id] ?? [];
                                          return {
                                            ...previous,
                                            [token.id]: event.target.checked
                                              ? [...current, tool.name]
                                              : current.filter(name => name !== tool.name),
                                          };
                                        })}
                                      />
                                      <span>
                                        <strong>{tool.name}</strong>
                                        <span className={`status-pill risk-${tool.risk}`}>{tool.risk}</span>
                                        {tool.risk !== "read" && (
                                          <small className="connection-meta">
                                            {requiresStageScope
                                              ? "requires reviews:write; create a key with staging enabled"
                                              : "can stage, you approve"}
                                          </small>
                                        )}
                                      </span>
                                    </label>
                                  );
                                }) : <p className="connection-meta">No enabled HTTP tools for this connection.</p>}
                              </fieldset>
                            )}
                            <button
                              className="secondary-button"
                              type="button"
                              aria-label={`Save tool access for ${token.name || token.principal_preview}`}
                              disabled={busy || !selected || chosenNames.length === 0}
                              onClick={() => void saveToolGrant(token)}
                            >
                              Save tool access
                            </button>
                          </>
                        )}
                        {currentGrants.length > 0 && (
                          <ul className="agent-tool-grants">
                            {currentGrants.map(grant => (
                              <li key={grant.id}>
                                <span><strong>{grant.tool_name}</strong> · {grant.connection_alias}</span>
                                <button
                                  className="text-button"
                                  type="button"
                                  aria-label={`Revoke tool grant ${grant.tool_name}`}
                                  disabled={busy}
                                  onClick={() => void revokeToolGrant(grant)}
                                >
                                  Revoke
                                </button>
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    );
                  })()}
                  {state === "active" && (
                    <button
                      className="text-button"
                      type="button"
                      aria-label={`Revoke ${token.name || token.principal_preview}`}
                      onClick={() => setConfirming(token)}
                    >
                      Revoke
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        ) : (
          <EmptyState icon={<KeyRound />} title="No agent keys">Create a scoped key to connect an agent to approved knowledge.</EmptyState>
        )}
      </section>

      <section className="panel-card">
        <div className="card-heading">
          <div>
            <h2>Connect an agent</h2>
            <p className="section-sub">Start with approved-knowledge reads. Provider access is per-key and per-tool; notes and staged writes still need human review.</p>
          </div>
        </div>
        <form className="ingest-form" onSubmit={createToken}>
          <div className="form-field">
            <label htmlFor="agent-key-name">Key name</label>
            <input id="agent-key-name" value={name} onChange={event => setName(event.target.value)} maxLength={120} required placeholder="Research assistant" />
          </div>
          <div className="form-field">
            <label htmlFor="agent-key-ceiling">Privacy ceiling</label>
            <select id="agent-key-ceiling" value={ceiling} onChange={event => setCeiling(event.target.value as typeof ceiling)}>
              <option value="public">Public only</option>
              <option value="internal">Public + internal</option>
              <option value="role">Everything I can see</option>
            </select>
          </div>
          <div className="form-field">
            <label htmlFor="agent-key-expiry">Expiry</label>
            <select id="agent-key-expiry" value={expiry} onChange={event => setExpiry(event.target.value)}>
              <option value="720">30 days</option>
              <option value="2160">90 days</option>
              <option value="8760">365 days</option>
              <option value="never">Never</option>
            </select>
          </div>
          <label className="toggle-row">
            <span><strong>Can add notes for review</strong><small>Allows source capture; a person still approves every proposal.</small></span>
            <input
              type="checkbox"
              checked={canAddNotes}
              onChange={event => setCanAddNotes(event.target.checked)}
            />
          </label>
          <label className="toggle-row">
            <span><strong>Can stage granted write tools</strong><small>Adds reviews:write. Actions wait for the connection owner to approve.</small></span>
            <input
              type="checkbox"
              checked={canStageTools}
              onChange={event => setCanStageTools(event.target.checked)}
            />
          </label>
          <p className="connection-meta">Included scopes: {AGENT_READ_SCOPES.join(", ")}, tools:run. Provider tools still require an explicit grant for this key.</p>
          <button className="primary-button" disabled={busy || !name.trim() || !workspaceSlug}>{busy ? "Creating key…" : "Create agent key"}</button>
        </form>
      </section>

      <section className="panel-card" aria-labelledby="agent-activity-title">
        <div className="card-heading">
          <div>
            <h2 id="agent-activity-title">What agents read</h2>
            <p className="section-sub">Recent searches and cited knowledge, scoped to what this credential may see.</p>
          </div>
        </div>
        <form
          className="agent-activity-filter"
          onSubmit={event => {
            event.preventDefault();
            setActorFilter(actorInput.trim());
          }}
        >
          <label htmlFor="agent-activity-actor">Filter by actor</label>
          <input
            id="agent-activity-actor"
            value={actorInput}
            onChange={event => setActorInput(event.target.value)}
            placeholder="Key preview or local-mcp"
          />
          <button className="secondary-button" type="submit">Filter</button>
          {actorFilter && <button className="text-button" type="button" onClick={() => { setActorInput(""); setActorFilter(""); }}>Clear filter</button>}
        </form>
        {loading ? <p role="status">Loading agent activity…</p> : activity.length ? (
          <ul className="agent-activity-list">
            {activity.map((event, index) => (
              <li key={`${event.knowledge_id}-${event.created_at}-${index}`}>
                <div className="agent-activity-meta">
                  <strong>{event.actor || "Unknown actor"}</strong>
                  <span>{event.context}</span>
                  <time dateTime={event.created_at}>{new Date(event.created_at).toLocaleString()}</time>
                </div>
                <p><strong>Query:</strong> {event.query || "—"}</p>
                <p>{event.statement}</p>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState icon={<Activity />} title="No agent reads yet">Searches and cited knowledge will appear here.</EmptyState>
        )}
      </section>

      {issuedToken && (
        <section className="panel-card agent-issued-key" aria-labelledby="issued-key-title">
          <h2 id="issued-key-title">Copy your new key</h2>
          <p role="alert"><strong>This key cannot be shown again.</strong> Copy it now, then close this panel to clear it from the page.</p>
          <label htmlFor="issued-agent-key">One-time key</label>
          <div className="agent-key-copy-row">
            <code id="issued-agent-key">{issuedToken.principal}</code>
            <button className="secondary-button" type="button" onClick={() => void copyText(issuedToken.principal, "Key")}><Copy size={15}/> Copy key</button>
          </div>
          <label htmlFor="issued-agent-config">Hosted MCP configuration</label>
          <pre id="issued-agent-config">{mcpConfig}</pre>
          <div className="agent-issued-actions">
            <button className="secondary-button" type="button" onClick={() => void copyText(mcpConfig, "MCP config")}><Copy size={15}/> Copy config</button>
            <button className="text-button" type="button" onClick={() => { setIssuedToken(null); setCopyState(""); }}>Close and clear key</button>
          </div>
          {copyState && <p role="status">{copyState}</p>}
        </section>
      )}

      {confirming && (
        <section className="panel-card agent-revoke-confirm" role="alertdialog" aria-modal="true" tabIndex={-1} aria-labelledby="revoke-agent-title" aria-describedby="revoke-agent-description">
          <h2 id="revoke-agent-title">Revoke this key?</h2>
          <p id="revoke-agent-description">Revoking {confirming.name || confirming.principal_preview} immediately stops API and linked hosted MCP access.</p>
          <div className="agent-issued-actions">
            <button className="text-button" type="button" disabled={busy} onClick={() => setConfirming(null)}>Cancel</button>
            <button className="primary-button" type="button" disabled={busy} onClick={() => void revokeToken()}>{busy ? "Revoking…" : "Confirm revoke"}</button>
          </div>
        </section>
      )}
    </div>
  );
}

export function AgentsView({ connections }: { connections: McpConnection[] | null }) {
  const compact = useMediaQuery("(max-width: 880px)");
  const clientLabel = (c: McpConnection) => c.client_name || c.user_agent?.split(" ")[0] ||
    (c.source_kind === "oauth" ? "OAuth client" : "Direct bearer");
  return (
    <div className="panel-card">
      <div className="card-heading">
        <div>
          <h2>MCP clients</h2>
          <p className="section-sub">Agents that have reached this Brain. Tools are read-only. Approval stays here in the console.</p>
        </div>
        <Brain size={21} />
      </div>
      {connections === null ? (
        <EmptyState icon={<Brain size={26} />} title="Only owners and admins can see MCP clients">
          You can still connect an agent: add this Brain’s <code>/mcp</code> URL to Antigravity, Cursor or Claude and sign in. Ask an owner or admin to check which clients have connected.
        </EmptyState>
      ) : connections.length && compact ? (
        <div className="ob-clients">
          {connections.map(c => <details key={c.id}>
            <summary><strong>{clientLabel(c)}</strong><span>{c.role} · {c.status}</span></summary>
            <p>{c.source_kind === "oauth" ? "OAuth" : "API key"} · <code>{c.principal_preview}</code></p>
            <p>{c.access_count} calls · Last seen {timeAgo(c.last_seen)}</p>
            {c.user_agent && <small>{c.user_agent}</small>}
          </details>)}
        </div>
      ) : connections.length ? (
        <div className="overview-table-scroll">
          <table className="overview-table">
            <thead>
              <tr>
                <th scope="col">Client</th>
                <th scope="col">Auth</th>
                <th scope="col">Principal</th>
                <th scope="col">Role</th>
                <th scope="col" className="num">Calls</th>
                <th scope="col">Last seen</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {connections.map((c) => {
                const label = clientLabel(c);
                return (
                  <tr key={c.id}>
                    <td>
                      <strong>{label}</strong>
                      {c.user_agent ? <small style={{ display: "block", color: "var(--muted-foreground)" }}>{c.user_agent}</small> : null}
                    </td>
                    <td>{c.source_kind === "oauth" ? "OAuth" : "API key"}</td>
                    <td><code>{c.principal_preview}</code></td>
                    <td>{c.role}</td>
                    <td className="num">{c.access_count}</td>
                    <td>{timeAgo(c.last_seen)}</td>
                    <td>{c.status}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState icon={<Brain size={26} />} title="No MCP clients yet">
          Add this Brain’s <code>/mcp</code> URL to an agent (Antigravity, Cursor, Claude) and call a tool. A connection appears here the first time a client authenticates.
        </EmptyState>
      )}
    </div>
  );
}

export function CaptureDialog({ onClose, onCreated, onError }: { onClose: () => void; onCreated: () => Promise<void>; onError: (value: string) => void }) {
  const client = useBrainClient();
  const [saving, setSaving] = useState(false);
  const dialogRef = useModalDialog();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setSaving(true);
    try {
      await client.createSource({
        title: String(data.get("title")),
        kind: String(data.get("kind")),
        sensitivity: String(data.get("sensitivity")),
        content: String(data.get("content")),
      });
      await onCreated();
    } catch (requestError) {
      onError(requestError instanceof Error ? requestError.message : "Source import failed.");
      setSaving(false);
    }
  }

  return (
    <dialog ref={dialogRef} className="capture-dialog" aria-labelledby="capture-title" onCancel={(event) => { event.preventDefault(); onClose(); }}>
      <header><div><span className="eyebrow">New source</span><h1 id="capture-title">Capture original material</h1><p>Original content is preserved before extraction begins.</p></div><button className="ghost-icon" type="button" onClick={onClose} aria-label="Close capture form"><X size={20} /></button></header>
      <form action="/api/v1/sources" method="post" onSubmit={submit}>
        <div className="form-field"><label htmlFor="source-title">Title</label><input id="source-title" name="title" required minLength={3} maxLength={240} autoFocus placeholder="e.g. Founder interview, September" /></div>
        <div className="form-row">
          <div className="form-field"><label htmlFor="source-kind">Source type</label><select id="source-kind" name="kind" defaultValue="note"><option value="note">Note</option><option value="research">Research</option><option value="interview">Interview</option><option value="decision">Decision</option></select></div>
          <div className="form-field"><label htmlFor="source-sensitivity">Visibility</label><select id="source-sensitivity" name="sensitivity" defaultValue="private"><option value="private">Private</option><option value="internal">Internal</option><option value="public">Public</option></select></div>
        </div>
        <div className="form-field"><label htmlFor="source-content">Source content</label><textarea id="source-content" name="content" rows={10} required minLength={20} maxLength={100000} placeholder="Paste a project lesson, interview transcript, research note, or decision…" aria-describedby="content-help" /><span id="content-help" className="field-help">The original stays unchanged. Extracted ideas enter your review inbox.</span></div>
        <footer><button className="secondary-button" type="button" onClick={onClose}>Cancel</button><button className="primary-button" type="submit" disabled={saving}><Sparkles size={17} />{saving ? "Extracting…" : "Capture and extract"}</button></footer>
      </form>
    </dialog>
  );
}

function readyToRestore(preview: RestorePreview | null) {
  return preview?.valid === true && preview.empty_workspace === true && !preview.blocked && !preview.blockers?.length;
}

function TransferPanel({ onTransferred }: { onTransferred: () => Promise<void> }) {
  const client = useBrainClient();
  const [backup, setBackup] = useState<unknown>(null);
  const [fileName, setFileName] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [preview, setPreview] = useState<TransferPreview | null>(null);
  const [result, setResult] = useState<TransferPreview | null>(null);
  const [confirmation, setConfirmation] = useState("");
  const [previewing, setPreviewing] = useState(false);
  const [transferring, setTransferring] = useState(false);
  const [reading, setReading] = useState(false);
  const [error, setError] = useState("");

  function handleFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0];
    if (!file) return;
    setFileName(file.name);
    setBackup(null);
    setPreview(null);
    setResult(null);
    setConfirmation("");
    setPassphrase("");
    setError("");
    setReading(true);
    const reader = new FileReader();
    reader.onloadend = () => setReading(false);
    reader.onload = () => {
      try {
        setBackup(JSON.parse(String(reader.result)));
      } catch {
        setError("Select a valid JSON or .oib backup file.");
      }
    };
    reader.onerror = () => setError("Could not read the selected backup file.");
    reader.readAsText(file);
  }

  async function handlePreview() {
    if (backup === null) return;
    setPreviewing(true);
    setPreview(null);
    setConfirmation("");
    setError("");
    setResult(null);
    try {
      const response = await client.previewTransfer(backup, passphrase || undefined);
      setPreview(response);
      setConfirmation("");
      if (!readyToRestore(response) || !response.source_workspace_id) {
        setError(response.blockers?.join("; ") || "This backup cannot be transferred.");
        setPassphrase("");
      }
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : "Transfer preview failed.",
      );
      setPassphrase("");
    } finally {
      setPreviewing(false);
    }
  }

  async function handleTransfer() {
    const sourceWorkspaceId = preview?.source_workspace_id;
    if (
      backup === null ||
      !readyToRestore(preview) ||
      previewing || transferring ||
      !sourceWorkspaceId ||
      confirmation !== sourceWorkspaceId
    ) {
      return;
    }
    setTransferring(true);
    setError("");
    try {
      const response = await client.transfer(
        backup,
        passphrase || undefined,
        sourceWorkspaceId,
      );
      if (!readyToRestore(response) || response.source_workspace_id !== sourceWorkspaceId) {
        setError(response.blockers?.join("; ") || "Transfer failed.");
        setPreview(null);
        return;
      }
      setResult(response);
      setPreview(response);
      setPassphrase("");
      await onTransferred();
    } catch (requestError) {
      setPreview(null);
      setError(requestError instanceof Error ? requestError.message : "Transfer failed.");
    } finally {
      setTransferring(false);
      setPassphrase("");
    }
  }

  const needsEmptyWorkspace =
    preview?.blockers?.some((blocker) => blocker.toLowerCase().includes("empty workspace")) ??
    error.toLowerCase().includes("empty workspace");
  const displayPreview = result ?? preview;

  return (
    <div className="transfer-panel">
      <p>
        Move a backup from another Brain into this empty workspace. Only owners and admins can
        transfer; credentials, members, grants, and sessions are left behind.
      </p>
      <div className="form-field">
        <label htmlFor="transfer-file">Select Backup File (.oib or .json)</label>
        <input
          id="transfer-file"
          type="file"
          disabled={reading || previewing || transferring}
          accept=".oib,.json,application/json"
          onChange={handleFileChange}
        />
        {fileName && <span className="field-help">Selected: {fileName}</span>}
      </div>
      <div className="form-field">
        <label htmlFor="transfer-passphrase">Passphrase (if the backup is encrypted)</label>
        <input
          id="transfer-passphrase"
          type="password"
          autoComplete="off"
          value={passphrase}
          disabled={previewing || transferring}
          onChange={(event) => {
            setPassphrase(event.currentTarget.value);
            setPreview(null);
            setConfirmation("");
            setError("");
          }}
        />
        <span className="field-help">The passphrase is sent only in the request body.</span>
      </div>
      {error && <p role="alert" className="inline-error">{error}</p>}
      {needsEmptyWorkspace && !displayPreview && (
        <p className="field-help">
          Create a new empty workspace first, then select it and preview this transfer again.
        </p>
      )}
      <button
        type="button"
        className="secondary-button"
        disabled={previewing || transferring || backup === null}
        onClick={handlePreview}
      >
        {previewing ? "Previewing…" : "Preview transfer"}
      </button>

      {displayPreview && (
        <section className="transfer-preview" aria-label="Transfer preview">
          <h3>{result ? "Transfer complete" : "Backup preview"}</h3>
          <p>
            Source workspace:{" "}
            <code>{displayPreview.source_workspace_id ?? "Not available"}</code>
          </p>
          <p>
            Schema v{displayPreview.schema_version}
            {!result && ` · ${readyToRestore(displayPreview) && displayPreview.source_workspace_id ? "Ready to transfer" : "Blocked"} · Target ${displayPreview.empty_workspace ? "is empty" : "is not empty"}`}
          </p>
          <h4>{result ? "Transferred counts" : "Backup counts"}</h4>
          <dl className="transfer-counts">
            {Object.entries(displayPreview.counts).map(([name, count]) => (
              <div key={name}>
                <dt>{name.replaceAll("_", " ")}</dt>
                <dd>{count}</dd>
              </div>
            ))}
          </dl>
          {!result && (
            <>
              <h4>Left behind</h4>
              {displayPreview.dropped.length ? (
                <ul className="transfer-dropped">
                  {displayPreview.dropped.map((item) => <li key={item}>{item}</li>)}
                </ul>
              ) : (
                <p>Nothing is left behind.</p>
              )}
              {displayPreview.blockers?.length ? (
                <ul className="transfer-blockers">
                  {displayPreview.blockers.map((blocker) => <li key={blocker}>{blocker}</li>)}
                </ul>
              ) : null}
              {readyToRestore(displayPreview) && displayPreview.source_workspace_id && (
                <div className="form-field">
                  <label htmlFor="transfer-confirmation">
                    Type the source workspace ID to confirm
                  </label>
                  <input
                    id="transfer-confirmation"
                    value={confirmation}
                    onChange={(event) => setConfirmation(event.currentTarget.value)}
                    autoComplete="off"
                  />
                </div>
              )}
            </>
          )}
          {result && (
            <p role="status">
              {result.remapped_ids} records received new IDs. Source excerpts and review history
              were preserved.
            </p>
          )}
          {needsEmptyWorkspace && (
            <p className="field-help">
              Create a new empty workspace first, then select it and preview this transfer again.
            </p>
          )}
        </section>
      )}

      {preview && !result && (
        <button
          type="button"
          className="primary-button"
          disabled={
            transferring ||
            !readyToRestore(preview) ||
            !preview.source_workspace_id ||
            confirmation !== preview.source_workspace_id
          }
          onClick={handleTransfer}
        >
          {transferring ? "Moving Brain…" : "Move a Brain here"}
        </button>
      )}
    </div>
  );
}

export function ExportRestoreDialog({
  onClose,
  onNotice,
  onRestored,
  onTransferred,
}: {
  onClose: () => void;
  onNotice: (value: string) => void;
  onRestored: () => Promise<void>;
  onTransferred: () => Promise<void>;
}) {
  const client = useBrainClient();
  const [tab, setTab] = useState<"export" | "restore" | "transfer">("export");
  const [passphrase, setPassphrase] = useState("");
  const [exporting, setExporting] = useState(false);
  const [restorePassphrase, setRestorePassphrase] = useState("");
  const [fileContent, setFileContent] = useState<unknown>(null);
  const [fileName, setFileName] = useState("");
  const [preview, setPreview] = useState<RestorePreview | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [confirmEmpty, setConfirmEmpty] = useState(false);
  const [reading, setReading] = useState(false);
  const [restoreError, setRestoreError] = useState("");
  const [exportError, setExportError] = useState("");
  const dialogRef = useModalDialog();

  async function handleExport() {
    setExporting(true);
    setExportError("");
    try {
      const { blob, filename } = await client.exportWorkspace(passphrase || undefined);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.click();
      URL.revokeObjectURL(url);
      onNotice(`Export downloaded (${filename})${passphrase ? " with Fernet encryption." : "."}`);
      onClose();
    } catch (err) {
      setExportError(err instanceof Error ? err.message : "Export failed.");
    } finally {
      setExporting(false);
    }
  }

  function handleFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    setFileName(file.name);
    setFileContent(null);
    setConfirmEmpty(false);
    setRestoreError("");
    setPreview(null);
    setReading(true);
    const reader = new FileReader();
    reader.onloadend = () => setReading(false);
    reader.onerror = () => setRestoreError("Could not read the selected backup file.");
    reader.onload = () => {
      try {
        const text = String(reader.result);
        const parsed = JSON.parse(text);
        setFileContent(parsed);
      } catch {
        setFileContent(reader.result);
      }
    };
    reader.readAsText(file);
  }

  async function handlePreview() {
    if (!fileContent) return;
    setPreviewing(true);
    setRestoreError("");
    setConfirmEmpty(false);
    try {
      const res = await client.previewRestore(fileContent, restorePassphrase || undefined);
      setPreview(res);
      if (!readyToRestore(res)) {
        setRestoreError(res.blockers?.join("; ") || res.reason || "Restore requires a valid backup and an empty workspace.");
      }
    } catch (err) {
      setRestoreError(err instanceof Error ? err.message : "Restore preview failed.");
    } finally {
      setPreviewing(false);
    }
  }

  async function handleRestore() {
    if (!fileContent || !readyToRestore(preview) || !confirmEmpty || restoring) return;
    setRestoring(true);
    try {
      const response = await client.restoreWorkspace(fileContent, restorePassphrase || undefined);
      if (!readyToRestore(response)) throw new Error(response.blockers?.join("; ") || "Restore not confirmed.");
      await onRestored();
    } catch (err) {
      setRestoreError(err instanceof Error ? err.message : "Restore failed.");
      setPreview(null);
      setConfirmEmpty(false);
    } finally {
      setRestoring(false);
    }
  }

  return (
    <dialog
      ref={dialogRef}
      className="capture-dialog"
      aria-labelledby="backup-title"
      onCancel={(e) => { e.preventDefault(); onClose(); }}
    >
      <header>
        <div>
          <span className="eyebrow">Workspace Persistence</span>
          <h1 id="backup-title">Backup & Restore</h1>
          <p>Export portable snapshots, restore, or move a Brain into this workspace.</p>
        </div>
        <button className="ghost-icon" type="button" onClick={onClose} aria-label="Close dialog">
          <X size={20} />
        </button>
      </header>

      <PanelTabs label="Backup operations" value={tab} onChange={setTab} options={[
        { value: "export", label: "Export" },
        { value: "restore", label: "Restore" },
        { value: "transfer", label: "Move a Brain here" },
      ]}>

      <TabPanel value="export">
        {exportError && <p role="alert" className="inline-error">{exportError}</p>}
        <div style={{ display: "grid", gap: "1rem" }}>
          <p style={{ margin: 0, fontSize: "13px", color: "var(--muted)" }}>
            Downloads a complete portable archive (Schema v4) containing all sources, versions, spans, canonical knowledge, and bi-temporal histories.
          </p>

          <div className="form-field">
            <label htmlFor="export-passphrase">
              Encryption Passphrase <small style={{ fontWeight: 400, color: "var(--muted)" }}>(Optional)</small>
            </label>
            <input
              id="export-passphrase"
              type="password"
              value={passphrase}
              onChange={(e) => setPassphrase(e.target.value)}
              placeholder="Leave empty for plaintext JSON"
            />
            <span className="field-help">
              When provided, data is encrypted with Fernet (AES-128-CBC + HMAC-SHA256), using a key derived with PBKDF2-HMAC-SHA256 (100,000 iterations).
            </span>
          </div>

          <footer style={{ marginTop: "0.5rem" }}>
            <button className="secondary-button" type="button" onClick={onClose}>
              Cancel
            </button>
            <button
              className="primary-button"
              type="button"
              disabled={exporting}
              onClick={handleExport}
            >
              <Download size={16} />
              {exporting ? "Generating…" : passphrase ? "Export Encrypted (.oib)" : "Export JSON"}
            </button>
          </footer>
        </div>
      </TabPanel>
      <TabPanel value="restore">
        <div style={{ display: "grid", gap: "1rem" }}>
          <p style={{ margin: 0, fontSize: "13px", color: "var(--muted)" }}>
            Restore imports a backup archive into an empty workspace. Existing records cannot be overwritten.
          </p>

          <div className="form-field">
            <label htmlFor="restore-file">Select Backup File (.json or .oib)</label>
            <input
              id="restore-file"
              type="file"
              disabled={reading || previewing || restoring}
              accept=".json,.oib"
              onChange={handleFileChange}
            />
            {fileName && <span className="field-help">Selected: {fileName}</span>}
          </div>

          <div className="form-field">
            <label htmlFor="restore-passphrase">
              Decryption Passphrase <small style={{ fontWeight: 400, color: "var(--muted)" }}>(If file is encrypted)</small>
            </label>
            <input
              id="restore-passphrase"
              type="password"
              value={restorePassphrase}
              disabled={previewing || restoring}
              onChange={(e) => {
                setRestorePassphrase(e.target.value);
                setPreview(null);
                setConfirmEmpty(false);
                setRestoreError("");
              }}
              placeholder="Enter passphrase if required"
            />
          </div>

          {preview && (
            <div style={{ padding: "0.75rem", border: "1px solid var(--line)", borderRadius: "6px", background: "var(--surface-soft)", fontSize: "12px" }}>
              <strong>Backup Preview:</strong> Schema v{preview.schema_version} · Valid: {preview.valid ? "Yes" : "No"} · Empty workspace: {preview.empty_workspace ? "Yes" : "No"}
              <div style={{ marginTop: "4px", color: "var(--muted)" }}>
                Sources: {preview.counts?.sources ?? 0} · Knowledge: {preview.counts?.canonical_items ?? 0} · Spans: {preview.counts?.spans ?? 0}
              </div>
            </div>
          )}
          {restoreError && <p role="alert" className="inline-error">{restoreError}</p>}
          {readyToRestore(preview) && (
            <label style={{ display: "flex", alignItems: "center", gap: "8px", fontSize: "12px", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={confirmEmpty}
                onChange={(e) => setConfirmEmpty(e.target.checked)}
              />
              <span>I confirm restore into this workspace</span>
            </label>
          )}

          <footer style={{ marginTop: "0.5rem" }}>
            <button className="secondary-button" type="button" onClick={onClose}>
              Cancel
            </button>
            {!readyToRestore(preview) ? (
              <button
                className="secondary-button"
                type="button"
                disabled={previewing || !fileContent}
                onClick={handlePreview}
              >
                {previewing ? "Inspecting…" : "Preview Restore"}
              </button>
            ) : (
              <button
                className="primary-button"
                type="button"
                disabled={restoring || !confirmEmpty}
                onClick={handleRestore}
              >
                <Upload size={16} />
                {restoring ? "Restoring…" : "Restore Workspace"}
              </button>
            )}
          </footer>
        </div>
      </TabPanel>
      <TabPanel value="transfer">
        <TransferPanel onTransferred={onTransferred} />
      </TabPanel>
      </PanelTabs>
    </dialog>
  );
}
