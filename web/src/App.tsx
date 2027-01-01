import { Operations, Proactivity } from "./Operations";
import { EmptyState, LoadingState, OverviewView, InboxView, BrainView, SourcesView, AskView, StudioView, ActivateView, AnalyticsPreview, AuditView, AgentsView, AgentAccessView, ConnectorsView, CaptureDialog, ExportRestoreDialog } from "./LivePages";
import { FormEvent, KeyboardEvent as ReactKeyboardEvent, ReactNode, RefObject, Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import { Activity, Archive, BarChart3, BookOpen, Boxes, Brain, Check, ChevronLeft, CircleDot, Download, FileText, History, Home, Inbox, GitBranch, KeyRound, Layers3, ListChecks, MessageSquareText, Mic2, Moon, Plus, Search, ShieldCheck, Sparkles, Sun, TriangleAlert, UserCheck, Users, X } from "lucide-react";
import { BrainClientContext } from "./client";
import { createDemoClient } from "./demo";
import { buildGoogleAuthUrl, consumeGoogleRedirect, googleSignInAvailable } from "./google-signin";
import { Alert } from "@/components/arc/alert/alert";
import { Button } from "@/components/arc/button/button";
import { Input } from "@/components/arc/input/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/arc/tabs/tabs";
import vellum from "./assets/optimism/vellum.webp";
import { CheckupView } from "./Checkup";
import { PeopleView } from "./People";
import { ProfileView } from "./Profile";
import { WorkingMemoryView } from "./WorkingMemory";
import { BrandMark } from "./shell/BrandMark";
import { MobileNav } from "./shell/MobileNav";
import { TopNav } from "./shell/TopNav";
import type { NavItem } from "./shell/navigation";
import { useMediaQuery } from "./shell/useMediaQuery";
import { goTo, openSiteHome, readRoute, SHOW_LANDING, type View } from "./routes";
import { BrainField } from "./motion/BrainField";
import { useWebMcp } from "./webmcp/useWebMcp";
import { api, type AuthUser, Draft, Forbidden, Integrity, InterviewSession, Knowledge, McpConnection, Overview, Proposal, Source, clearToken, getSession, hasToken, setToken, Unauthorized } from "./api";

function loadMcpConnections(client: Pick<typeof api, "mcpConnections">): Promise<McpConnection[] | null> {
  return client.mcpConnections().catch((error: unknown) => {
    if (error instanceof Forbidden) return null;
    throw error;
  });
}

// Screens most visits never open load when they are first needed.
const ArchitecturePage = lazy(() => import("./ArchitecturePage"));
const LandingPage = lazy(() => import("./LandingPage"));
const PreviewPage = lazy(() => import("./PreviewPages").then((module) => ({ default: module.PreviewPage })));
const GraphMap = lazy(() => import("./GraphMap").then((module) => ({ default: module.GraphMap })));

const primaryNav: NavItem[] = [
  { id: "overview", label: "Home", icon: Home },
  { id: "inbox", label: "Review", icon: Inbox },
  { id: "brain", label: "Brain", icon: Brain },
  { id: "ask", label: "Ask", icon: MessageSquareText },
  { id: "sources", label: "Sources", icon: Archive },
  { id: "graph", label: "Graph", icon: GitBranch },
  { id: "api-keys", label: "Agents", icon: KeyRound },
];
const moreNav: NavItem[] = [
  { id: "import", label: "Import", icon: Plus },
  { id: "profile", label: "Profile", icon: UserCheck },
  { id: "checkup", label: "Fact check", icon: ListChecks },
  { id: "people", label: "People & projects", icon: Users },
  { id: "working-memory", label: "Working Memory", icon: Layers3 },
  { id: "studio", label: "Studio", icon: Mic2 },
  { id: "activate", label: "Activate", icon: Sparkles },
  { id: "analytics", label: "Analytics", icon: BarChart3 },
  { id: "connectors", label: "Connectors", icon: Boxes },
  { id: "agents", label: "MCP setup", icon: Brain },
  { id: "audit", label: "Audit", icon: Activity },
  { id: "workspaces", label: "Workspaces", icon: Boxes, future: true },
  { id: "turns", label: "Agent runs", icon: History },
  { id: "proactivity", label: "Proactivity", icon: CircleDot },
  { id: "insights", label: "Insights", icon: Activity, future: true },
  { id: "requests", label: "Requests", icon: Activity, future: true },
  { id: "settings", label: "Settings", icon: ShieldCheck, future: true },
];

/** Preview pages are mock-ups: the demo shows them, the live console leaves them out. */
function visibleNav(showPreviews: boolean, canManageSettings = false) {
  return {
    primary: primaryNav.filter((item) => showPreviews || !item.future),
    more: moreNav
      .filter((item) =>
        item.id === "settings"
          ? showPreviews || canManageSettings
          : showPreviews || !item.future,
      )
      .map((item) =>
        item.id === "settings" && canManageSettings ? { ...item, future: false } : item,
      ),
  };
}

const titleMap: Record<View, { title: string; description: string }> = {
  overview: {
    title: "Home",
    description: "Your sources, review queue, and approved knowledge at a glance.",
  },
  inbox: {
    title: "Review",
    description: "Inspect every proposal beside its original evidence before it becomes part of the Brain.",
  },
  checkup: {
    title: "Fact check",
    description: "Read approved facts one at a time beside their source, then keep, fix or retire each one.",
  },
  people: {
    title: "People & projects",
    description: "The people, companies, projects and topics your approved knowledge is about, and what it says about each.",
  },
  profile: {
    title: "Owner profile",
    description: "Your maintained static facts and dynamic context, built strictly from approved canonical knowledge.",
  },
  brain: {
    title: "Your Brain",
    description: "Search approved knowledge and inspect the evidence behind it.",
  },
  studio: {
    title: "Intelligence Studio",
    description: "Capture expert knowledge through guided interviews and assemble drafts from approved intelligence.",
  },
  activate: {
    title: "Activate intelligence",
    description: "Assemble approved knowledge and its citations into context for briefs, articles, and agents.",
  },
  analytics: {
    title: "Intelligence analytics",
    description: "Inspect current knowledge counts, review status, and evidence health. Usage and business outcomes are not measured yet.",
  },
  sources: {
    title: "Source library",
    description: "Original evidence and its versions, separate from approved knowledge.",
  },
  audit: {
    title: "Audit trail",
    description: "See why the system believes what it believes, what changed, and which items need attention.",
  },
  ask: {
    title: "Ask",
    description: "Ask a question across approved knowledge and inspect the original evidence behind the response.",
  },
  import: { title: "Import", description: "Capture original text or import ChatGPT and Claude conversations as reviewable proposals." },
  workspaces: { title: "Workspaces", description: "Browse spaces for different teams and projects." },
  "working-memory": { title: "Working Memory", description: "Agents' expiring notes, and a search through source text nobody has reviewed yet." },
  graph: { title: "Graph", description: "Your sources grouped by area. Click one to see what it taught the Brain." },
  connectors: { title: "Connectors", description: "Connect apps, review permissions, and keep actions governed." },
  connections: { title: "Connectors", description: "Connect apps, review permissions, and keep actions governed." },
  "api-keys": { title: "Agent access", description: "Create scoped agent keys and review what they read." },
  agents: { title: "Agents & MCP", description: "Connect coding tools to your own Brain deployment." },
  requests: { title: "Requests", description: "Inspect API operations and latency separately from domain events." },
  insights: { title: "Insights", description: "Preview how usage patterns could be reported." },
  turns: { title: "Agent runs", description: "Track research goals and inspect each agent’s steps." },
  proactivity: { title: "Proactivity", description: "Control when the Brain responds to incoming channel events." },
  settings: { title: "Settings", description: "Manage appearance and preview future administration controls." },
};

function readTheme(): "light" | "dark" {
  // Paper first, like trulyagentic.io, unless this person or their system chose dark.
  const system = window.matchMedia?.("(prefers-color-scheme: dark)")?.matches ? "dark" : "light";
  try {
    const saved = localStorage.getItem("brain.theme");
    return saved === "light" || saved === "dark" ? saved : system;
  } catch { return system; }
}

type PaletteItem = {
  id: string;
  label: string;
  hint?: string;
  group: string;
  icon: ReactNode;
  run: () => void;
};

function CommandPalette({ knowledge, sources, showPreviews, canManageSettings, onNavigate, onClose, focusFallbackRef }: {
  showPreviews: boolean;
  canManageSettings: boolean;
  knowledge: Knowledge[]; sources: Source[]; onNavigate: (view: View, record?: string) => void; onClose: () => void; focusFallbackRef: RefObject<HTMLButtonElement | null>;
}) {
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const fallback = focusFallbackRef.current;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    inputRef.current?.focus();
    return () => {
      if (dialog.open && typeof dialog.close === "function") dialog.close();
      if (previous?.isConnected && !previous.closest("[inert],[aria-hidden=true]")) previous.focus();
      else fallback?.focus();
    };
  }, [focusFallbackRef]);

  const items = useMemo<PaletteItem[]>(() => {
    const needle = query.toLowerCase().trim();
    const hit = (value: string) => !needle || value.toLowerCase().includes(needle);
    const navGroups = visibleNav(showPreviews, canManageSettings);
    const navRows = [
      ...navGroups.primary.map((item) => ({ item, group: "Primary" })),
      ...navGroups.more.map((item) => ({ item, group: "More" })),
    ];
    const nav: PaletteItem[] = navRows.map(({ item, group }) => {
      const Icon = item.icon;
      return {
        id: `nav-${item.id}`,
        label: item.label,
        hint: item.future ? "Preview" : undefined,
        group,
        icon: <Icon size={16} aria-hidden="true" />,
        run: () => onNavigate(item.id),
      };
    });
    const canon: PaletteItem[] = knowledge
      .filter((item) => hit(`${item.statement} ${item.type} ${item.source_title}`))
      .slice(0, 5)
      .map((item) => ({
        id: `knowledge-${item.id}`,
        label: item.statement,
        hint: `${item.type} · v${item.version}`,
        group: "Approved knowledge",
        icon: <BookOpen size={16} aria-hidden="true" />,
        run: () => onNavigate("brain", item.id),
      }));
    const library: PaletteItem[] = sources
      .filter((item) => hit(`${item.title} ${item.kind}`))
      .slice(0, 4)
      .map((item) => ({
        id: `source-${item.id}`,
        label: item.title,
        hint: `${item.kind} · v${item.current_version}`,
        group: "Source library",
        icon: <FileText size={16} aria-hidden="true" />,
        run: () => onNavigate("sources", item.id),
      }));
    const filteredNav = nav.filter((item) => hit(item.label));
    return [...filteredNav, ...canon, ...library];
  }, [query, knowledge, sources, onNavigate, showPreviews, canManageSettings]);

  useEffect(() => {
    dialogRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView?.({ block: "nearest" });
  }, [active, query]);

  function handleKey(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActive((prev) => (items.length ? (prev + 1) % items.length : 0));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((prev) => (items.length ? (prev - 1 + items.length) % items.length : 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      const item = items[active];
      if (item) { onClose(); item.run(); }
    }
  }

  const groups = items.reduce<Record<string, PaletteItem[]>>((acc, item) => {
    (acc[item.group] ??= []).push(item);
    return acc;
  }, {});
  const flatIndex = (item: PaletteItem) => items.indexOf(item);

  return (
    <dialog ref={dialogRef} className="palette" aria-label="Search and jump to" onCancel={(event) => { event.preventDefault(); onClose(); }}>
      <div className="palette-field">
        <Search size={18} aria-hidden="true" />
        <input
          ref={inputRef}
          type="text"
          value={query}
          onChange={(event) => { setQuery(event.target.value); setActive(0); }}
          onKeyDown={handleKey}
          placeholder="Search knowledge, sources, or jump to a view…"
          aria-label="Search knowledge, sources, or jump to a view"
          aria-controls="palette-results"
          aria-activedescendant={items[active] ? `palette-option-${items[active].id}` : undefined}
        />
        <kbd>esc</kbd>
      </div>
      <div className="palette-results" id="palette-results" role="listbox" aria-label="Results">
        {items.length === 0 && <p className="palette-empty">Nothing matches “{query}”. Try a shorter phrase.</p>}
        {Object.entries(groups).map(([group, groupItems]) => (
          <div className="palette-group" key={group}>
            <span className="palette-group-label">{group}</span>
            {groupItems.map((item) => (
              <button
                key={item.id}
                id={`palette-option-${item.id}`}
                type="button"
                role="option"
                tabIndex={-1}
                aria-selected={flatIndex(item) === active}
                className={`palette-item ${flatIndex(item) === active ? "palette-item--active" : ""}`}
                onMouseMove={() => setActive(flatIndex(item))}
                onClick={() => { onClose(); item.run(); }}
              >
                <span className="palette-item-icon">{item.icon}</span>
                <span className="palette-item-label">{item.label}</span>
                <span className="palette-item-hint">{item.hint}</span>
              </button>
            ))}
          </div>
        ))}
      </div>
      <div className="palette-foot">
        <span><kbd>↑</kbd><kbd>↓</kbd> navigate</span>
        <span><kbd>↵</kbd> open</span>
        <span>{items.length} result{items.length === 1 ? "" : "s"}</span>
      </div>
    </dialog>
  );
}

function GateFrame({
  children,
  theme,
  onThemeChange,
}: {
  children: ReactNode;
  theme: "light" | "dark";
  onThemeChange: (theme: "light" | "dark") => void;
}) {
  const themeLabel = theme === "dark" ? "Switch to light theme" : "Switch to dark theme";
  return (
    <div className="gate-page ob-gate-frame">
      <section
        className="ob-gate-plate"
        aria-hidden="true"
        style={{ backgroundImage: `linear-gradient(180deg, var(--ob-color-scrim) 0%, transparent 26%, var(--ob-color-scrim) 100%), url("${vellum}")` }}
      >
        <div className="ob-gate-plate-brand"><BrandMark/><span>Truly Agentic</span></div>
        <BrainField approved={0} held={0}/>
        <p className="ob-gate-motto">Your knowledge,<br/>in your hands.</p>
      </section>
      <div className="ob-gate-door">
        <button
          type="button"
          className="ob-gate-theme"
          aria-label={themeLabel}
          onClick={() => onThemeChange(theme === "dark" ? "light" : "dark")}
        >
          {theme === "dark" ? <Sun size={19} aria-hidden="true"/> : <Moon size={19} aria-hidden="true"/>}
        </button>
        {children}
      </div>
    </div>
  );
}

/* The access credential is deliberately not part of the bundle. An unauthenticated
   browser is met with a gate: machine token paste always works; human sign-in
   appears when the deployment has an identity provider configured. */
function AccessGate({ refused, onUnlock, theme, onThemeChange }: {
  refused: boolean;
  onUnlock: () => void;
  theme: "light" | "dark";
  onThemeChange: (theme: "light" | "dark") => void;
}) {
  const [value, setValue] = useState("");
  const [mode, setMode] = useState<"token" | "signin">("token");
  const [signInAvailable, setSignInAvailable] = useState(false);
  const [provider, setProvider] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [localError, setLocalError] = useState("");
  const wantsGoogle =
    signInAvailable && mode === "signin" && provider === "google" && googleSignInAvailable();
  /* A pasted Google ID token cannot carry the single-use nonce the server
     issues for each redirect, so the server refuses it: Google sign-in is the
     redirect only. */
  const pasteAllowed = !(mode === "signin" && provider === "google");

  async function startGoogleSignIn() {
    if (busy) return;
    setLocalError("");
    setBusy(true);
    try {
      const { nonce } = await api.authNonce();
      window.location.assign(buildGoogleAuthUrl(nonce));
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "Sign-in failed.");
      setBusy(false);
    }
  }

  useEffect(() => {
    let cancelled = false;
    api.authStatus().then((status) => {
      if (cancelled) return;
      setSignInAvailable(status.sign_in_available);
      setProvider(status.provider);
      if (status.sign_in_available) setMode("signin");
    }).catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  /* Real Google sign-in goes through a top-level redirect (see google-signin.ts
     for why the embedded button is not used); the ID-token exchange for a
     session happens in App so a return lands correctly on any screen. */

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!pasteAllowed || !value.trim() || busy) return;
    setLocalError("");
    setBusy(true);
    try {
      if (mode === "signin") {
        await api.login(value.trim());
      } else {
        setToken(value.trim());
      }
      onUnlock();
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  }

  const title =
    mode === "signin"
      ? provider === "firebase" || provider === "google"
        ? "Sign in to your Brain."
        : "Sign in with your identity credential."
      : "Welcome to your Brain.";
  const copy =
    mode === "signin"
      ? provider === "firebase" || provider === "google"
        ? "Use your Google account. Your membership still decides what you can reach."
        : "Enter the development identity credential provisioned for this Brain."
      : "Enter the access token from your Brain administrator to open the workspace.";
  const label = mode === "signin" ? "Sign-in credential" : "Access token";
  const placeholder =
    mode === "signin"
      ? provider === "firebase"
        ? "Paste Firebase ID token"
        : "e.g. dev-alice"
      : "Paste the token you were given";

  const panel = (
    <>
      {(refused || localError) && (
        <Alert tone="danger" title={localError || "That credential was refused. Check it and try again."} />
      )}
      {wantsGoogle && (
        <>
          {/* Minted at click, not render (see google-signin.ts): the state/nonce
              pair must survive untouched from click until the redirect returns. */}
          <Button className="ob-gate-primary" type="button" loading={busy} onClick={() => { void startGoogleSignIn(); }}>
            Sign in with Google
          </Button>
        </>
      )}
      {!pasteAllowed && !wantsGoogle && (
        <Alert tone="danger" title="Google sign-in is not set up for this console. Use an access token instead."/>
      )}
      {pasteAllowed && <Input
        id="brain-token"
        className="ob-gate-input"
        label={label}
        type="password"
        value={value}
        onChange={(event) => setValue(event.target.value)}
        placeholder={placeholder}
        description="Stored for this browser tab only. Close the tab to clear access."
        autoComplete="off"
        spellCheck={false}
        autoFocus
      />}
      <div className="gate-actions">
        {pasteAllowed && (
          <Button className="ob-gate-primary" type="submit" loading={busy} disabled={!value.trim()}>
            {mode === "signin" ? "Sign in" : "Open the Brain"}
          </Button>
        )}
        <span className="gate-hint">
          {mode === "signin"
            ? "No membership yet? Ask an owner to invite you."
            : "No token? Ask whoever runs this Brain."}
        </span>
        {SHOW_LANDING ? (
          <a className="gate-back" href="#/">← Back to home</a>
        ) : (
          <button className="gate-back" type="button" onClick={() => openSiteHome()}>
            ← Back to home
          </button>
        )}
      </div>
    </>
  );

  return (
    <GateFrame theme={theme} onThemeChange={onThemeChange}>
      <form className="gate-card ob-gate-form" onSubmit={submit}>
        <div className="gate-wordmark">
          <BrandMark/>
          <span>Open Brain</span>
        </div>
        <h1 className="gate-title">{title}</h1>
        <p className="gate-copy">{copy}</p>
        {signInAvailable ? (
          <Tabs className="ob-gate-tabs" value={mode} onValueChange={(next) => { setMode(next as "token" | "signin"); setLocalError(""); }}>
            <TabsList className="ob-gate-tabs-list" aria-label="Sign-in method">
              <TabsTrigger className="ob-gate-tab" value="signin">Sign in</TabsTrigger>
              <TabsTrigger className="ob-gate-tab" value="token">Access token</TabsTrigger>
            </TabsList>
            <TabsContent className="ob-gate-tab-content" value={mode}>
              <div className="gate-panel">{panel}</div>
            </TabsContent>
          </Tabs>
        ) : (
          <div className="gate-panel">{panel}</div>
        )}
      </form>
    </GateFrame>
  );
}

/* The first-owner claim. A verified sign-in proves who someone is; reach still
   needs a membership. When this Brain has no members yet, the signed-in person
   claims ownership once — deliberately, and it stops working the moment anyone
   else is a member (POST /auth/bootstrap fails closed). Mirrors the access-gate
   look so the hand-off from sign-in is seamless. */
function ClaimGate({ onClaimed, theme, onThemeChange }: {
  onClaimed: () => void;
  theme: "light" | "dark";
  onThemeChange: (theme: "light" | "dark") => void;
}) {
  const [busy, setBusy] = useState(false);
  const [localError, setLocalError] = useState("");
  async function claim() {
    if (busy) return;
    setLocalError("");
    setBusy(true);
    try {
      await api.bootstrap();
      onClaimed();
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "Could not claim this Brain.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <GateFrame theme={theme} onThemeChange={onThemeChange}>
      <div className="gate-card ob-gate-form">
        <div className="gate-wordmark">
          <BrandMark/>
          <span>Open Brain</span>
        </div>
        <h1 className="gate-title">Claim this Brain.</h1>
        <p className="gate-copy">
          You're signed in, but this workspace has no members yet. Claim it once to become its
          owner. It is a deliberate step that stops working the moment anyone else is a member.
        </p>
        {localError && <Alert tone="danger" title={localError} />}
        <div className="gate-actions">
          <Button className="ob-gate-primary" type="button" onClick={claim} loading={busy}>Claim this Brain</Button>
          <span className="gate-hint">Only works while the workspace is empty.</span>
        </div>
      </div>
    </GateFrame>
  );
}

export default function App() {
  const [route, setRoute] = useState(readRoute);
  const view = route.view;
  const demoClient = useMemo(createDemoClient, []);
  const client = route.screen === "demo" ? demoClient : api;
  const [theme, setTheme] = useState<"light" | "dark">(() => readTheme());
  const [overview, setOverview] = useState<Overview | null>(null);
  const [sources, setSources] = useState<Source[]>([]);
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [knowledge, setKnowledge] = useState<Knowledge[]>([]);
  const [integrity, setIntegrity] = useState<Integrity | null>(null);
  const [currentUser, setCurrentUser] = useState<AuthUser | null>(null);
  const [canRunDreaming, setCanRunDreaming] = useState(false);
  const [canManageSettings, setCanManageSettings] = useState(false);
  const [interviews, setInterviews] = useState<InterviewSession[]>([]);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [mcpConnections, setMcpConnections] = useState<McpConnection[] | null>([]);
  const [loadedClient, setLoadedClient] = useState<typeof api | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [showCapture, setShowCapture] = useState(false);
  const [showBackup, setShowBackup] = useState(false);
  const [mobileMoreOpen, setMobileMoreOpen] = useState(false);
  const [settingsSection, setSettingsSection] = useState("General");
  const currentSection = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    currentSection.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [route.view, settingsSection]);
  const compact = useMediaQuery("(max-width: 880px)");
  const medium = useMediaQuery("(max-width: 1180px)");
  const searchButtonRef = useRef<HTMLButtonElement>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [askSeed, setAskSeed] = useState("");
  // The token is not in the bundle, so the page starts locked until this browser
  // presents one. `tokenRefused` only distinguishes a wrong token from none.
  const [tokenRequired, setTokenRequired] = useState(!hasToken());
  const [tokenRefused, setTokenRefused] = useState(false);
  // Signed in (a human session) but not yet a member of any workspace. The
  // invariant is "sessions prove who, memberships grant reach", so this shows the
  // explicit first-owner claim instead of an empty workspace that would 403.
  const [needsMembership, setNeedsMembership] = useState(false);

  useEffect(() => {
    const sync = () => {
      const next = readRoute();
      if (next.screen !== route.screen) { setLoading(true); setError(""); setLoadedClient(null); setOverview(null); setSources([]); setProposals([]); setKnowledge([]); setIntegrity(null); setInterviews([]); setDrafts([]); setMcpConnections([]); }
      setRoute(next);
    };
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, [route.screen]);

  useEffect(() => {
    const publicLanding = route.screen === "landing" && SHOW_LANDING;
    document.documentElement.dataset.theme = publicLanding ? "light" : theme;
    document.documentElement.dataset.surface = publicLanding ? "public" : "console";
  }, [route.screen, theme]);

  function changeTheme(next: "light" | "dark") {
    try { localStorage.setItem("brain.theme", next); } catch { /* Preference remains in memory. */ }
    setTheme(next);
  }

  async function refresh() {
    try {
      setError("");
      const [overviewData, sourceData, proposalData, knowledgeData, integrityData, interviewData, draftData, mcpConnectionData] = await Promise.all([
        client.overview(), client.sources(), client.proposals(), client.knowledge("", { limit: 500 }), client.integrity(), client.interviews(), client.drafts(), loadMcpConnections(client),
      ]);
      setOverview(overviewData);
      setSources(sourceData);
      setProposals(proposalData);
      setKnowledge(knowledgeData);
      setIntegrity(integrityData);
      setInterviews(interviewData);
      setDrafts(draftData);
      setMcpConnections(mcpConnectionData);
      setLoadedClient(client);
    } catch (requestError) {
      recordRequestError(requestError);
    } finally {
      setLoading(false);
    }
  }

  // A refused token reopens the access screen; anything else is a real failure
  // of the Brain and belongs in the error banner.
  function recordRequestError(requestError: unknown) {
    if (requestError instanceof Unauthorized) {
      setCurrentUser(null);
      setCanManageSettings(false);
      clearToken();
      setTokenRefused(true);
      setTokenRequired(true);
      setLoading(false);
      return;
    }
    setError(requestError instanceof Error ? requestError.message : "Could not load the workspace.");
  }

  async function signOut() {
    try {
      await api.logout();
    } catch (signOutError) {
      setError(
        signOutError instanceof Error
          ? signOutError.message
          : "Sign-out didn't finish. Try again in a minute.",
      );
      return;
    }
    setCurrentUser(null);
    setCanManageSettings(false);
    setNeedsMembership(false);
    setTokenRefused(false);
    setTokenRequired(true);
    goTo("login");
  }

  function unlock() {
    setCurrentUser(null);
    setCanManageSettings(false);
    setTokenRefused(false);
    setLoading(true);
    setTokenRequired(false);
    setRoute({ screen: "console", view: "overview" });
    goTo("console", "overview");
  }

  useEffect(() => {
    const claimCode = new URLSearchParams(window.location.hash.slice(1)).get("claim");
    if (!claimCode) return;
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    api.claimLocalToken(claimCode)
      .then((token) => {
        setToken(token);
        unlock();
      })
      .catch(() => setTokenRefused(true));
  }, []);

  /* Returning from a Google redirect sign-in: exchange the ID token from the
     URL fragment for a session exactly once (the fragment is cleared as it is
     consumed). Lives here rather than in the gate so a return is honoured on
     every screen it can land on. */
  useEffect(() => {
    const result = consumeGoogleRedirect();
    if (result.kind === "none") return;
    if (result.kind === "error") {
      queueMicrotask(() => {
        setTokenRequired(true);
        setTokenRefused(true);
      });
      return;
    }
    api.login(result.idToken, result.nonce)
      .then(() => unlock())
      .catch(() => {
        setTokenRequired(true);
        setTokenRefused(true);
      });
  }, []);

  useEffect(() => {
    // Nothing is requested before a token is present: an unauthenticated page
    // load must not reach the API at all.
    if (needsMembership) return; // claim first; there is no workspace to load yet
    if ((tokenRequired && route.screen !== "demo") || !["console", "demo"].includes(route.screen)) return;
    let active = true;
    const loadWorkspace = () => {
      Promise.all([client.overview(), client.sources(), client.proposals(), client.knowledge("", { limit: 500 }), client.integrity(), client.interviews(), client.drafts(), loadMcpConnections(client)])
        .then(([overviewData, sourceData, proposalData, knowledgeData, integrityData, interviewData, draftData, mcpConnectionData]) => {
          if (!active) return;
          setOverview(overviewData);
          setSources(sourceData);
          setProposals(proposalData);
          setKnowledge(knowledgeData);
          setIntegrity(integrityData);
          setInterviews(interviewData);
          setDrafts(draftData);
          setMcpConnections(mcpConnectionData);
          setLoadedClient(client);
        })
        .catch((requestError: unknown) => {
          if (!active) return;
          recordRequestError(requestError);
        })
        .finally(() => {
          if (active) setLoading(false);
        });
    };
    // A human session proves who this is; reach still needs a membership. Check
    // first so a signed-in stranger gets the explicit claim step rather than a
    // workspace load that 403s. The machine-token and demo paths carry reach
    // already, so they skip the check.
    if (route.screen === "console" && getSession()) {
      client.me()
        .then((me) => {
          if (!active) return;
          setCurrentUser(me.user);
          const canManageWorkspace = me.memberships.some((membership) => {
            if (!membership || typeof membership !== "object") return false;
            const details = membership as { workspace_id?: unknown; role?: unknown };
            return details.workspace_id === "ws_default" &&
              (details.role === "owner" || details.role === "admin");
          });
          setCanRunDreaming(canManageWorkspace);
          setCanManageSettings(canManageWorkspace);
          if (me.memberships.length === 0) {
            setNeedsMembership(true);
            setLoading(false);
            return;
          }
          setNeedsMembership(false);
          loadWorkspace();
        })
        .catch(() => {
          if (active) loadWorkspace();
        });
    } else {
      loadWorkspace();
    }
    return () => { active = false; };
  }, [tokenRequired, route.screen, client, needsMembership]);

  useEffect(() => {
    function handleCommandSearch(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen(true);
        setMobileMoreOpen(false);
      }
    }
    document.addEventListener("keydown", handleCommandSearch);
    return () => document.removeEventListener("keydown", handleCommandSearch);
  }, []);

  function navigate(next: View, record?: string) {
    setRoute({ ...route, view: next, record });
    goTo(route.screen === "demo" ? "demo" : "console", next, record);
    setMobileMoreOpen(false);
    if (next !== view) window.scrollTo({ top: 0, behavior: "instant" });
  }

  function askQuestion(question: string) {
    setAskSeed(question);
    navigate("ask");
  }

  const workspaceOpen = ["console", "demo"].includes(route.screen) && loadedClient === client
    && (route.screen === "demo" || !tokenRequired);
  useWebMcp(client, workspaceOpen, { navigate, refresh });

  const current = titleMap[view];
  const navigation = visibleNav(route.screen === "demo", canManageSettings);
  const proposalCount = loadedClient === client ? proposals.length : 0;
  const accountStatus = route.screen === "demo"
    ? "Demo workspace"
    : ["localhost", "127.0.0.1"].includes(window.location.hostname)
      ? "Local host"
      : "Hosted interface";
  const engineStatus = route.screen === "demo"
    ? "sample"
    : overview?.engine?.available
      ? "available"
      : overview
        ? "unavailable"
        : "unknown";
  const capture = () => route.screen === "demo" ? navigate("import") : setShowCapture(true);

  // Console-first builds keep the public site off unless VITE_SHOW_LANDING=true.
  if (route.screen === "landing") return SHOW_LANDING ? <Suspense fallback={null}><LandingPage /></Suspense> : <AccessGate refused={tokenRefused} onUnlock={unlock} theme={theme} onThemeChange={changeTheme} />;
  // Architecture is always public (no credential) so the live site can document the trust model.
  if (route.screen === "architecture") return <Suspense fallback={null}><ArchitecturePage theme={theme} onThemeChange={changeTheme} /></Suspense>;
  if (route.screen === "login" || (route.screen === "console" && tokenRequired)) return <AccessGate refused={tokenRefused} onUnlock={unlock} theme={theme} onThemeChange={changeTheme} />;
  if (route.screen === "console" && needsMembership) return <ClaimGate onClaimed={() => { setNeedsMembership(false); setLoading(true); }} theme={theme} onThemeChange={changeTheme} />;

  return (
    <BrainClientContext.Provider value={client}><div className="app-shell ob-app-shell" data-view={view}>
      <a className="skip-link" href="#main-content" inert={compact && mobileMoreOpen} onClick={e => { e.preventDefault(); document.getElementById("main-content")?.focus(); }}>Skip to content</a>
      {compact ? (
        <MobileNav
          primaryItems={navigation.primary}
          moreItems={navigation.more}
          view={view}
          proposalCount={proposalCount}
          demo={route.screen === "demo"}
          status={accountStatus}
          engineStatus={engineStatus}
          theme={theme}
          moreOpen={mobileMoreOpen}
          searchButtonRef={searchButtonRef}
          onMoreOpenChange={setMobileMoreOpen}
          onNavigate={navigate}
          onSearch={() => setPaletteOpen(true)}
          onThemeChange={changeTheme}
          onCapture={capture}
          onChangeAccessToken={() => goTo("login")}
          onBackup={() => setShowBackup(true)}
          user={route.screen === "demo" ? null : currentUser}
          onSignOut={signOut}
        />
      ) : (
        <TopNav
          primaryItems={navigation.primary}
          moreItems={navigation.more}
          view={view}
          proposalCount={proposalCount}
          medium={medium}
          demo={route.screen === "demo"}
          status={accountStatus}
          engineStatus={engineStatus}
          theme={theme}
          searchButtonRef={searchButtonRef}
          onNavigate={navigate}
          onSearch={() => setPaletteOpen(true)}
          onThemeChange={changeTheme}
          onCapture={capture}
          onChangeAccessToken={() => goTo("login")}
          onBackup={() => setShowBackup(true)}
          user={route.screen === "demo" ? null : currentUser}
          onSignOut={signOut}
        />
      )}
      <div className="ob-main-column" inert={compact && mobileMoreOpen}>
        <main key={view} id="main-content" className="ob-main-content" data-layout={view === "graph" ? "canvas" : ["import", "connectors", "connections", "agents", "api-keys", "insights", "proactivity", "settings"].includes(view) ? "narrow" : "wide"} tabIndex={-1}>
          {!["overview", "graph"].includes(view) && (
            <header className="ob-page-heading">
              <div><h1>{view === "settings" ? settingsSection : current.title}</h1><p>{current.description}</p></div>
              {view === "brain" && <div className="ob-page-actions"><button className="secondary-button btn--pill" onClick={() => navigate("checkup")}><ListChecks size={17} /> Check facts</button><button className="secondary-button btn--pill" onClick={() => navigate("ask")}><MessageSquareText size={17} /> Ask the Brain</button></div>}
              {view === "sources" && <button className="primary-button btn--pill" onClick={capture}><Plus size={17} /> Add source</button>}
              {view === "audit" && route.screen !== "demo" && <button className="secondary-button btn--pill" onClick={() => setShowBackup(true)}><Download size={17} /> Export / Restore data</button>}
            </header>
          )}

          {view === "settings" && (
            <nav className="ob-settings-nav" aria-label="Settings navigation">
              <button type="button" className="ob-settings-back" onClick={() => navigate("overview")}>
                <ChevronLeft size={14} aria-hidden="true"/>Back
              </button>
              {["General", "Governance", "Team", "Usage", "Advanced", "Account"].map((section) => (
                <button
                  key={section}
                  ref={settingsSection === section ? currentSection : undefined}
                  type="button"
                  aria-current={settingsSection === section ? "page" : undefined}
                  onClick={() => setSettingsSection(section)}
                >
                  <span>{section}</span>
                  {!["General", "Governance"].includes(section) && <>{" "}<small>Preview</small></>}
                </button>
              ))}
            </nav>
          )}

          {error && <div className="alert alert--error" role="alert"><X size={18} /><span>{error}</span><button onClick={refresh}>Retry loading</button><button onClick={() => setError("")}>Dismiss</button></div>}
          {notice && <div className="alert alert--success" role="status"><Check size={18} /><span>{notice}</span><button onClick={() => setNotice("")}>Dismiss</button></div>}

          {route.screen === "demo" && ["overview", "inbox", "brain", "sources", "ask", "studio", "activate", "analytics", "audit", "turns", "proactivity"].includes(view) && <div className="preview-banner"><Sparkles size={16}/><strong>Demo workspace</strong><span>Sample data only. No live services.</span></div>}
          {(loading || loadedClient !== client) && !["import", "workspaces", "working-memory", "graph", "connectors", "connections", "api-keys", "agents", "requests", "insights", "turns", "proactivity", "settings"].includes(view) ? error ? <EmptyState icon={<TriangleAlert />} title="Workspace unavailable">Loading failed. Use Retry loading above to try again. No sample data has replaced your workspace.</EmptyState> : <LoadingState /> : (
            <Suspense fallback={<LoadingState />}>
              {view === "overview" && overview && <OverviewView overview={overview} proposals={proposals} knowledge={knowledge} sources={sources} integrity={integrity} onNavigate={navigate} onAsk={askQuestion} onCapture={() => route.screen === "demo" ? navigate("import") : setShowCapture(true)} />}
              {view === "inbox" && <InboxView proposals={proposals} canRunDreaming={route.screen !== "demo" && canRunDreaming} onChanged={refresh} onNotice={setNotice} onError={setError} />}
              {view === "brain" && <BrainView recordId={route.record} onSelect={id=>navigate("brain", id ?? undefined)} initial={knowledge} total={overview?.canonical} onChanged={refresh} onNotice={setNotice} onError={setError} />}
              {view === "sources" && <SourcesView recordId={route.record} onSelect={id=>navigate("sources", id ?? undefined)} sources={sources} onChanged={refresh} onNotice={setNotice} onError={setError} />}
              {view === "ask" && <AskView onAssigned={id => navigate("turns", id)} initialQuestion={askSeed || undefined} onSeedConsumed={() => setAskSeed("")} />}
              {view === "studio" && <StudioView interviews={interviews} drafts={drafts} knowledge={knowledge} onChanged={refresh} onNotice={setNotice} onError={setError} />}
              {view === "activate" && <ActivateView knowledge={knowledge} onNavigate={navigate} onNotice={setNotice} />}
              {view === "analytics" && <AnalyticsPreview overview={overview} knowledge={knowledge} integrity={integrity} />}
              {view === "audit" && overview && <AuditView overview={overview} integrity={integrity} />}
              {view === "agents" && <AgentsView connections={mcpConnections} />}
              {view === "graph" && <GraphMap onOpenFact={id => navigate("brain", id)} onOpenSource={id => navigate("sources", id)} />}
              {view === "checkup" && <CheckupView onChanged={refresh} onNotice={setNotice} onError={setError} />}
              {view === "people" && <PeopleView recordId={route.record} onSelect={id=>navigate("people", id ?? undefined)} onNotice={setNotice} onError={setError} />}
              {view === "profile" && <ProfileView onOpenKnowledge={id => navigate("brain", id)} onNotice={setNotice} onError={setError} />}
              {(view === "connectors" || view === "connections") && <ConnectorsView demo={route.screen === "demo"} onChanged={refresh} onNotice={setNotice} onError={setError} />}
              {view === "working-memory" && <WorkingMemoryView onOpenKnowledge={id=>navigate("brain", id)} onOpenSource={id=>navigate("sources", id)} onChanged={refresh} onNotice={setNotice} onError={setError} />}
              {view === "api-keys" && route.screen === "console" && <AgentAccessView onNotice={setNotice} onError={setError} />}
              {view === "turns" && <Operations key={route.screen} record={route.record} onNavigate={navigate} />}
              {view === "proactivity" && <Proactivity key={route.screen} />}
              {(["import", "workspaces", "requests", "insights", "settings"].includes(view) || (view === "api-keys" && route.screen === "demo")) && <PreviewPage key={view} view={view} demo={route.screen === "demo"} onNavigate={navigate} onImported={refresh} theme={theme} onTheme={changeTheme} settingsSection={settingsSection} />}
            </Suspense>
          )}
        </main>
      </div>

      {showCapture && route.screen === "console" && (
        <CaptureDialog
          onClose={() => setShowCapture(false)}
          onCreated={async () => {
            setShowCapture(false);
            setNotice("Source captured and proposals added to your inbox.");
            await refresh();
            navigate("inbox");
          }}
          onError={setError}
        />
      )}
      {showBackup && route.screen === "console" && (
        <ExportRestoreDialog
          onClose={() => setShowBackup(false)}
          onNotice={setNotice}
          onRestored={async () => {
            setShowBackup(false);
            setNotice("Workspace restored from backup.");
            await refresh();
          }}
          onTransferred={async () => {
            await refresh();
          }}
        />
      )}
      {paletteOpen && (
        <CommandPalette
          knowledge={loadedClient === client ? knowledge : []}
          sources={loadedClient === client ? sources : []}
          showPreviews={route.screen === "demo"}
          canManageSettings={canManageSettings}
          onNavigate={navigate}
          focusFallbackRef={searchButtonRef}
          onClose={() => setPaletteOpen(false)}
        />
      )}
    </div></BrainClientContext.Provider>
  );
}
