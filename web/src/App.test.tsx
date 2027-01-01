import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { oauthNavigation } from "./oauthNavigation";
import { clearToken, mcpServerUrl, SESSION_KEY, TOKEN_KEY } from "./api";
import type { AgentToken } from "./api";

const overview = {
  sources: 1,
  proposals: 2,
  canonical: 1,
  pending_reviews: 1,
  active_canonical: 1,
  proposals_by_status: { proposed: 1, approved: 1, rejected: 0 },
  recent_activity: [],
  // The Overview reads this to show which engine produced the proposals, so a
  // fixture without it would crash the whole app rather than one pill.
  engine: {
    name: "deterministic",
    available: true,
    detail: "Local extraction, no inference",
    container_tag: "",
  },
};
const integrity = { stale_count: 0, conflict_count: 0, issues: [] };
const gardening = {
  generated_at: "2026-01-02T00:00:00Z",
  due_for_review: [],
  expired: [],
  source_changed: [],
  conflicts: [],
  duplicates: [],
  unused: [],
  counts: { due_for_review: 0, expired: 0, source_changed: 0, conflicts: 0, duplicates: 0, unused: 0 },
  total: 0,
};
const source = { id: "src_1", title: "Interview", kind: "interview", sensitivity: "private", content: "A sufficiently long source note for this fixture.", created_at: new Date().toISOString(), proposal_count: 1, current_version: 1, content_hash: "a".repeat(64) };
const proposal = { id: "prop_1", source_id: "src_1", source_title: "Interview", type: "belief", statement: "Approved context makes generated work more distinctive.", rationale: "Candidate extracted from source.", source_excerpt: "Approved context makes generated work more distinctive.", status: "proposed", critic_notes: "", summary: "Candidate extracted from source.", tags: '["context"]', created_at: new Date().toISOString() };
const knowledge = { id: "know_1", proposal_id: "prop_0", source_id: "src_1", source_title: "Interview", type: "belief", statement: "Proprietary context improves generated work.", rationale: "Grounded in experience.", source_excerpt: "Proprietary context improves generated work.", status: "canonical", inferred: true, version: 1, approved_at: new Date().toISOString(), revision_count: 1, stale: false, conflict_ids: [] };
const revision = { id: "rev_1", knowledge_id: knowledge.id, revision: 1, statement: knowledge.statement, rationale: knowledge.rationale, source_id: source.id, source_version_id: "srcv_1", source_span_id: "span_1", source_excerpt: knowledge.source_excerpt, change_note: "Initial approval", approved_at: knowledge.approved_at };
const relationEdge = { id: "edge_1", relation: "derives", direction: "outgoing", other_id: "know_premise", other_statement: "The reviewed premise supports this inference.", other_status: "canonical", proposal_id: "prop_derived", created_at: "2026-01-02T00:00:00Z" };
const agentKey: AgentToken = {
  id: "cred_agent_1",
  workspace_id: "ws_1",
  principal_preview: "brn_live_…9af3",
  role: "member",
  name: "Research agent",
  max_sensitivity: "public",
  scope: "brain:read,brain:ask",
  scopes: ["brain:read", "brain:ask"],
  expires_at: null,
  created_at: "2026-01-01T00:00:00Z",
  last_used_at: "2026-01-02T00:00:00Z",
  revoked_at: null,
  legacy_read_access: false,
  kind: "api_key",
  trusted: false,
};
const agentActivity = [{
  actor: agentKey.principal_preview,
  context: "search",
  query: "launch milestones",
  knowledge_id: knowledge.id,
  statement: knowledge.statement,
  created_at: "2026-01-02T00:00:00Z",
}];
const createdAgentKey = {
  id: "cred_agent_new",
  workspace_id: "ws_1",
  principal: "brn_live_one-time-secret",
  role: "member",
  name: "New agent",
  max_sensitivity: "public",
  scopes: ["brain:read", "brain:ask"],
  expires_at: "2026-02-01T00:00:00Z",
  created_at: "2026-01-02T00:00:00Z",
};

function mockJson(value: unknown) {
  return Promise.resolve({ ok: true, json: () => Promise.resolve(value) } as Response);
}

function mockSignedInSession(
  logoutResponse: () => Promise<Response>,
  role = "member",
  workspaceId = "ws_1",
) {
  clearToken();
  window.sessionStorage.setItem(SESSION_KEY, "test-session");
  const originalFetch = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation((input, init) => {
    const url = String(input);
    if (url.endsWith("/api/v1/auth/me")) {
      return mockJson({
        user: {
          id: "usr_ada",
          provider: "google",
          email: "ada@example.com",
          display_name: "Ada Lovelace",
          picture_url: "",
        },
        memberships: [{
          workspace_id: workspaceId,
          workspace_slug: "research-team",
          workspace_name: "Research team",
          role,
        }],
      });
    }
    if (url.endsWith("/api/v1/auth/logout")) return logoutResponse();
    if (url.endsWith("/api/v1/workspaces/default/policy")) {
      return mockJson({
        capture_approval_mode: "always_review",
        auto_approve_enabled: false,
        auto_approve_types: "fact,preference",
        auto_approve_max_sensitivity: "internal",
        require_clean_critic: true,
        require_zero_conflicts: true,
      });
    }
    return originalFetch(input, init);
  });
}

const plugins = [
  {
    id: "google-drive", name: "Google Drive", version: "1.0.0", description: "Drive files.", auth_type: "token", enabled: false, can_ingest: true,
    services: [{ id: "drive", name: "Drive", scopes: [], enabled: false }],
    tools: [{ name: "GOOGLE_DRIVE_FETCH_DOCUMENT", description: "Read one Drive file by id.", risk: "read", service: "drive" }],
  },
  {
    id: "x", name: "X", version: "1.0.0", description: "Posts.", auth_type: "bridge", enabled: true, can_ingest: false,
    services: [{ id: "posts", name: "Posts", scopes: [], enabled: true }],
    tools: [{ name: "X_CREATE_POST", description: "Publish a post.", risk: "external-send", service: "posts" }],
  },
];

describe("App", () => {
  let currentAgentTokens: AgentToken[];
  let currentToolGrants: Array<Record<string, unknown>>;
  let currentWebhooks: Array<Record<string, unknown>>;
  let currentMcpServers: Array<Record<string, unknown>>;
  let currentToolPolicies: Array<Record<string, unknown>>;

  beforeEach(() => {
    window.history.replaceState(null, "", window.location.pathname);
    vi.stubGlobal("scrollTo", vi.fn());
    currentAgentTokens = [agentKey];
    currentToolGrants = [];
    currentWebhooks = [];
    currentMcpServers = [];
    currentToolPolicies = [];
    // The bundle carries no token of its own, so the page meets every visitor —
    // including this test — with the access gate. A presented token is what
    // gets the workspace to render at all.
    window.sessionStorage.setItem(TOKEN_KEY, "test-token");
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/v1/agents/activity")) return mockJson(agentActivity);
      if (url.endsWith("/api/v1/workspaces")) {
        return mockJson([{ id: "ws_1", slug: "research-team", name: "Research team", created_at: "2026-01-01T00:00:00Z" }]);
      }
      if (url.endsWith("/tokens") && init?.method === "POST") {
        currentAgentTokens = [...currentAgentTokens, {
          ...agentKey,
          id: createdAgentKey.id,
          name: createdAgentKey.name,
          principal_preview: "brn_live_…c1ae",
        }];
        return mockJson(createdAgentKey);
      }
      if (url.endsWith("/tokens")) return mockJson(currentAgentTokens);
      if (url.includes("/tokens/") && init?.method === "DELETE") {
        const id = url.split("/").at(-1);
        currentAgentTokens = currentAgentTokens.map(token =>
          token.id === id ? { ...token, revoked_at: new Date().toISOString() } : token,
        );
        return Promise.resolve({ ok: true, status: 204 } as Response);
      }
      if (url.endsWith("/api/v1/tool-grants") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as {
          credential_id: string;
          connection_id: string;
          tools: string[];
        };
        const rows = body.tools.map((toolName, index) => ({
          id: `tgr_${currentToolGrants.length + index + 1}`,
          credential_id: body.credential_id,
          credential_name: agentKey.name,
          connection_id: body.connection_id,
          connection_alias: "Work Gmail",
          tool_name: toolName,
          created_at: "2026-01-02T00:00:00Z",
          revoked_at: null,
        }));
        currentToolGrants = [...currentToolGrants, ...rows];
        return mockJson(rows);
      }
      if (url.includes("/api/v1/tool-grants/") && init?.method === "DELETE") {
        const id = url.split("/").at(-1);
        currentToolGrants = currentToolGrants.filter(grant => grant.id !== id);
        return Promise.resolve({ ok: true, status: 204 } as Response);
      }
      if (url.endsWith("/api/v1/tool-grants")) return mockJson(currentToolGrants);
      if (url.endsWith("/api/v1/tool-policies") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        const created = {
          id: "tpl_test",
          created_by: "usr_owner",
          created_at: "2026-01-02T00:00:00Z",
          ...body,
        };
        currentToolPolicies = [created, ...currentToolPolicies];
        return mockJson(created);
      }
      if (url.includes("/api/v1/tool-policies/") && init?.method === "PATCH") {
        const policyId = url.split("/").at(-1);
        currentToolPolicies = currentToolPolicies.map((policy) => policy.id === policyId
          ? { ...policy, ...JSON.parse(String(init.body)) }
          : policy);
        return mockJson(currentToolPolicies.find((policy) => policy.id === policyId));
      }
      if (url.includes("/api/v1/tool-policies/") && init?.method === "DELETE") {
        currentToolPolicies = currentToolPolicies.filter((policy) => policy.id !== url.split("/").at(-1));
        return Promise.resolve({ ok: true, status: 204 } as Response);
      }
      if (url.endsWith("/api/v1/tool-policies")) return mockJson(currentToolPolicies);
      if (url.endsWith("/api/v1/webhooks") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as { name: string; channel: string; format: string };
        const created = {
          id: "whk_test",
          url: "https://brain.example/api/v1/triggers/webhooks/whk_test",
          secret: "one-time-webhook-secret",
          name: body.name,
          channel: body.channel,
          format: body.format,
          status: "active",
        };
        const { id, name, channel, format, status } = created;
        currentWebhooks = [{ id, name, channel, format, status }, ...currentWebhooks];
        return mockJson(created);
      }
      if (url.includes("/api/v1/webhooks/") && init?.method === "DELETE") {
        currentWebhooks = currentWebhooks.filter(row => row.id !== url.split("/").at(-1));
        return Promise.resolve({ ok: true, status: 204 } as Response);
      }
      if (url.endsWith("/api/v1/webhooks")) return mockJson(currentWebhooks);
      if (url.endsWith("/api/v1/mcp-servers") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as {
          name: string;
          slug: string;
          url: string;
          auth_type: string;
        };
        const created = {
          id: "mcs_test",
          plugin_id: `mcp-${body.slug}`,
          slug: body.slug,
          name: body.name,
          url: body.url,
          host: new URL(body.url).hostname,
          auth_type: body.auth_type,
          status: "active",
          created_at: "2026-01-02T00:00:00Z",
          tools_refreshed_at: null,
          tools: [],
        };
        currentMcpServers = [created, ...currentMcpServers];
        return mockJson(created);
      }
      if (url.includes("/api/v1/mcp-servers/") && url.includes("/tools/") && init?.method === "PATCH") {
        const [serverId, toolId] = url.split("/api/v1/mcp-servers/")[1].split("/tools/");
        const change = JSON.parse(String(init.body)) as { status?: string; risk?: string };
        currentMcpServers = currentMcpServers.map((server) => server.id === serverId
          ? {
            ...server,
            tools: (server.tools as Array<Record<string, unknown>>).map((tool) => tool.id === toolId
              ? { ...tool, ...change }
              : tool),
          }
          : server);
        const server = currentMcpServers.find((row) => row.id === serverId)!;
        const updated = (server.tools as Array<Record<string, unknown>>).find((tool) => tool.id === toolId);
        return mockJson(updated);
      }
      if (url.includes("/api/v1/mcp-servers/") && init?.method === "PATCH") {
        const serverId = url.split("/api/v1/mcp-servers/")[1];
        const change = JSON.parse(String(init.body)) as { status: string };
        currentMcpServers = currentMcpServers.map((server) => server.id === serverId
          ? { ...server, ...change }
          : server);
        return mockJson(currentMcpServers.find((server) => server.id === serverId));
      }
      if (url.includes("/api/v1/mcp-servers/") && init?.method === "DELETE") {
        currentMcpServers = currentMcpServers.filter((server) => server.id !== url.split("/").at(-1));
        return Promise.resolve({ ok: true, status: 204 } as Response);
      }
      if (url.includes("/api/v1/mcp-servers/") && init?.method === "POST") {
        return mockJson(currentMcpServers[0]);
      }
      if (url.endsWith("/api/v1/mcp-servers")) return mockJson(currentMcpServers);
      if (url.includes("/api/v1/local/claim")) return mockJson({ token: "local-claim-owner-token" });
      if (url.includes("/overview")) return mockJson(overview);
      if (url.includes("/api/v1/operations?")) return mockJson({
        runs: [], counts: {}, worker_online: false, worker_checked_at: null,
        can_execute: true, can_verify: true, pending_actions: 1,
      });
      if (url.includes("/api/v1/jobs?")) return mockJson([]);
      if (url.includes("/api/v1/agent-runs")) return mockJson([]);
      if (url.endsWith("/api/v1/agents")) return mockJson([]);
      if (url.includes("/integrity")) return mockJson(integrity);
      if (url.endsWith("/api/v1/gardening")) return mockJson(gardening);
      if (url.includes("/sources")) return mockJson([source]);
      if (url.includes("/proposals")) return mockJson([proposal]);
      if (url.includes("/knowledge/know_1/revisions")) return mockJson([revision]);
      if (url.includes("/knowledge/know_1/edges")) return mockJson([relationEdge]);
      if (url.includes("/knowledge")) return mockJson([knowledge]);
      if (url.includes("/chat")) return mockJson({ answer: knowledge.statement, grounded: true, citations: [{ knowledge_id: knowledge.id, source_id: source.id, source_title: source.title, excerpt: knowledge.source_excerpt }] });
      if (url.includes("/studio/interviews")) return mockJson([]);
      if (url.includes("/studio/drafts")) return mockJson([]);
      if (url.includes("/api/v1/plugins/") && url.includes("/connections")) return mockJson([]);
      if (url.endsWith("/api/v1/plugins")) return mockJson(plugins);
      if (url.includes("/connectors/ingest")) return mockJson(source);
      if (url.includes("/mcp/connections")) return mockJson([]);
      if (url.includes("/connections/app-config")) return mockJson({ redirect_uri: "https://bridge.trulyagentic.io/oauth/callback" });
      if (url.includes("/connections/app-credentials")) return mockJson({ toolkit_slug: "x", client_id: "cid", environment: "production", scopes: "tweet.read tweet.write", saved: true });
      if (url.includes("/connections/link")) return mockJson({ authorization_url: "https://example.com/authorize", session_uri: "su_sample" });
      if (url.includes("/oauth/verify")) return mockJson({ connected_account_id: "cac_sample", status: "ACTIVE" });
      if (url.includes("/api/v1/connections/")) return mockJson({ connected_account_id: "cac_sample", alias: "work-x" });
      if (url.includes("/api/v1/connections")) return mockJson([{ connected_account_id: "cac_sample", toolkit_slug: "x", alias: "personal-x", provider_account_id: "x-user-1", display_name: "anil", status: "ACTIVE", expires_at: null, credential_state: "present" }]);
      if (url.includes("/staged-actions/")) return mockJson({ id: "sta_sample", tool_name: "X_CREATE_POST", account_alias: "personal-x", payload: { text: "hi" }, status: "EXECUTED", result_urn: "urn:sample:1", error: "", created_at: "2026-10-18T00:00:00Z", decided_at: null });
      if (url.includes("/staged-actions")) return mockJson([{ id: "sta_sample", tool_name: "X_CREATE_POST", account_alias: "personal-x", payload: { text: "hi" }, status: "PENDING", result_urn: "", error: "", created_at: "2026-10-18T00:00:00Z", decided_at: null }]);
      return mockJson({});
    }));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    window.sessionStorage.clear();
    window.history.replaceState(null, "", "/");
  });

  it("loads the dashboard and navigates to approved knowledge", async () => {
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Personal Brain" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Brain" }));
    expect(screen.getByRole("heading", { name: "Your Brain" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: new RegExp(knowledge.statement) }));
    expect(screen.getByRole("heading", { name: knowledge.statement })).toBeInTheDocument();
  });

  it("shows inferred status and lazy-loads stored relation history", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "Brain" }));
    await user.click(screen.getByRole("button", { name: new RegExp(knowledge.statement) }));
    expect(screen.getByText("Inferred")).toBeInTheDocument();
    await user.click(screen.getByText("Relations"));
    expect(await screen.findByText("Derived from")).toBeInTheDocument();
    expect(screen.getByText(relationEdge.other_statement)).toBeInTheDocument();
  });

  it("shows the authenticated profile returned by /auth/me", async () => {
    clearToken();
    window.sessionStorage.setItem(SESSION_KEY, "test-session");
    const originalFetch = vi.mocked(fetch).getMockImplementation()!;
    const profile = {
      id: "usr_ada",
      provider: "google",
      email: "ada@example.com",
      display_name: "Ada Lovelace",
      picture_url: "https://lh3.googleusercontent.com/a/ada",
    };
    vi.mocked(fetch).mockImplementation((input, init) => {
      if (String(input).endsWith("/api/v1/auth/me")) {
        return mockJson({
          user: profile,
          memberships: [{
            workspace_id: "ws_1",
            workspace_slug: "research-team",
            workspace_name: "Research team",
            role: "member",
          }],
        });
      }
      return originalFetch(input, init);
    });

    render(<App />);

    expect(await screen.findByRole("button", { name: "Account: Ada Lovelace" }))
      .toBeInTheDocument();
    const picture = document.querySelector(".ob-avatar-disc img")!;
    expect(picture).toHaveAttribute("src", profile.picture_url);
    expect(picture).toHaveAttribute("referrerpolicy", "no-referrer");
  });

  it("clears the authenticated profile on sign-out", async () => {
    mockSignedInSession(() => Promise.resolve({ ok: true, status: 204 } as Response));
    const user = userEvent.setup();

    render(<App />);

    await user.click(await screen.findByRole("button", { name: "Account: Ada Lovelace" }));
    await user.click(screen.getByRole("button", { name: "Sign out" }));

    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Account: Ada Lovelace" })).toBeNull();
    });
    expect(window.sessionStorage.getItem(SESSION_KEY)).toBeNull();
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("/api/v1/auth/logout"),
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("clears the authenticated profile when the session is already unauthorized", async () => {
    mockSignedInSession(() => Promise.resolve({ ok: false, status: 401 } as Response));
    const user = userEvent.setup();

    render(<App />);

    await user.click(await screen.findByRole("button", { name: "Account: Ada Lovelace" }));
    await user.click(screen.getByRole("button", { name: "Sign out" }));

    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Account: Ada Lovelace" })).toBeNull();
    });
    expect(window.sessionStorage.getItem(SESSION_KEY)).toBeNull();
  });

  it("keeps the session when sign-out is rate limited", async () => {
    mockSignedInSession(() => Promise.resolve({ ok: false, status: 429 } as Response));
    const user = userEvent.setup();

    render(<App />);

    await user.click(await screen.findByRole("button", { name: "Account: Ada Lovelace" }));
    await user.click(screen.getByRole("button", { name: "Sign out" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Sign-out didn't finish. Try again in a minute.",
    );
    expect(screen.getByRole("button", { name: "Account: Ada Lovelace" })).toBeInTheDocument();
    expect(window.sessionStorage.getItem(SESSION_KEY)).toBe("test-session");
  });

  it("keeps the session when the sign-out request fails on the network", async () => {
    mockSignedInSession(() => Promise.reject(new TypeError("network failure")));
    const user = userEvent.setup();

    render(<App />);

    await user.click(await screen.findByRole("button", { name: "Account: Ada Lovelace" }));
    await user.click(screen.getByRole("button", { name: "Sign out" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Sign-out didn't finish. Try again in a minute.",
    );
    expect(screen.getByRole("button", { name: "Account: Ada Lovelace" })).toBeInTheDocument();
    expect(window.sessionStorage.getItem(SESSION_KEY)).toBe("test-session");
  });

  it("clears the authenticated profile after an Unauthorized response", async () => {
    clearToken();
    window.sessionStorage.setItem(SESSION_KEY, "test-session");
    const originalFetch = vi.mocked(fetch).getMockImplementation()!;
    let rejectOverview!: (response: Response) => void;
    const overviewResponse = new Promise<Response>((resolve) => {
      rejectOverview = resolve;
    });
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/me")) {
        return mockJson({
          user: {
            id: "usr_ada",
            provider: "google",
            email: "ada@example.com",
            display_name: "Ada Lovelace",
            picture_url: "",
          },
          memberships: [{
            workspace_id: "ws_1",
            workspace_slug: "research-team",
            workspace_name: "Research team",
            role: "member",
          }],
        });
      }
      if (url.endsWith("/api/v1/overview")) return overviewResponse;
      return originalFetch(input, init);
    });

    render(<App />);

    expect(await screen.findByRole("button", { name: "Account: Ada Lovelace" }))
      .toBeInTheDocument();
    rejectOverview({
      ok: false,
      status: 401,
      statusText: "Unauthorized",
      json: () => Promise.resolve({ detail: "Sign-in required" }),
    } as Response);

    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Account: Ada Lovelace" })).toBeNull();
    });
  });

  it("renders Graph with its own heading and full-bleed canvas layout", async () => {
    window.history.replaceState(null, "", "#/demo/graph");
    render(<App />);

    await screen.findByRole("tablist", { name: "Graph view" });
    expect(screen.getAllByRole("heading", { level: 1, name: "Graph" })).toHaveLength(1);
    expect(document.getElementById("main-content")).toHaveAttribute("data-layout", "canvas");
  });

  it("shows the access gate instead of accepting a legacy #token= link", async () => {
    clearToken();
    window.history.replaceState(null, "", "/#token=abc");
    vi.resetModules();
    const fresh = await import("./api");
    render(<App />);

    expect(await screen.findByPlaceholderText("Paste the token you were given")).toBeInTheDocument();
    expect(fresh.getToken()).toBe("");
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBeNull();
    expect(window.location.hash).not.toContain("token");
  });

  it("exchanges a one-time local claim fragment for the owner token", async () => {
    clearToken();
    window.history.replaceState(null, "", "#claim=single-use-local-code");
    render(<App />);

    expect(await screen.findByRole("heading", { name: "Personal Brain" })).toBeInTheDocument();
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe("local-claim-owner-token");
    expect(window.location.hash).not.toContain("claim");
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("/api/v1/local/claim"),
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ code: "single-use-local-code" }),
      }),
    );
    clearToken();
  });

  it("keeps top navigation search and horizontal Settings navigation usable in the isolated demo", async () => {
    window.location.hash = "/demo/overview";
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("Recently approved");
    expect(fetch).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Search or jump to… ⌘K" }));
    const search = screen.getByRole("dialog");
    await user.type(within(search).getByRole("textbox"), "Settings");
    await user.click(within(search).getByRole("option", { name: /Settings/ }));
    expect(screen.getByRole("heading", { name: "General" })).toBeInTheDocument();
    const navigation = screen.getByRole("navigation", { name: "Settings navigation" });
    await user.click(within(navigation).getByRole("button", { name: "Team Preview" }));
    expect(screen.getByRole("heading", { level: 1, name: "Team" })).toBeInTheDocument();
    expect(await screen.findByText("Settings for team are not connected in this UI phase.")).toBeInTheDocument();
    await user.click(within(navigation).getByRole("button", { name: "Back" }));
    expect(screen.getByRole("heading", { level: 1, name: "Personal Brain" })).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("asks a grounded question and renders evidence", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("Recently approved");
    await user.click(within(screen.getByRole("navigation", { name: "Primary navigation" })).getByRole("button", { name: "Ask" }));
    await user.click(screen.getByRole("button", { name: /Ask the Brain/i }));
    await waitFor(() => expect(screen.getByText("Grounded answer")).toBeInTheDocument());
    expect(screen.getByText(source.title)).toBeInTheDocument();
  });

  it("shows seven primary views and opens More without persisting it", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    const user = userEvent.setup();
    render(<App />);
    await screen.findByRole("heading", { name: "Recent activity" });
    const navigation = screen.getByRole("navigation", { name: "Primary navigation" });
    const labels = Array.from(navigation.querySelectorAll(".ob-nav-link"))
      .map((button) => button.querySelector("span")?.textContent);
    expect(labels).toEqual(["Home", "Review", "Brain", "Ask", "Sources", "Graph", "Agents"]);

    const more = within(navigation).getByRole("button", { name: "More" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: "Import" })).not.toBeInTheDocument();
    await user.click(more);
    expect(more).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: "Import" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(more).toHaveAttribute("aria-expanded", "false");
    expect(more).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Search or jump to… ⌘K" }));
    const paletteResults = screen.getByRole("listbox", { name: "Results" });
    expect(within(paletteResults).getByRole("option", { name: /Import/ })).toBeInTheDocument();
    expect(within(paletteResults).getByRole("option", { name: /MCP setup/ })).toBeInTheDocument();
  });

  it("navigates from Home and submits the seeded question once", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByRole("heading", { name: "Recent activity" });
    const question = "Which decision was approved last week?";
    const questionInput = screen.getByPlaceholderText("Ask your Brain…");
    await user.type(questionInput, question);
    await user.click(within(questionInput.closest("form") as HTMLFormElement).getByRole("button", { name: "Ask" }));

    expect(await screen.findByRole("heading", { name: "Ask" })).toBeInTheDocument();
    await waitFor(() => {
      const chatCalls = vi.mocked(fetch).mock.calls.filter(([input]) =>
        String(input).includes("/api/v1/chat"),
      );
      expect(chatCalls).toHaveLength(1);
      expect(JSON.parse(String(chatCalls[0][1]?.body))).toEqual({ question });
    });
    expect(screen.getByLabelText("Question")).toHaveValue(question);
  });

  it("shows immutable source provenance and knowledge history", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("Recently approved");

    await user.click(screen.getByRole("button", { name: "Sources" }));
    await user.click(screen.getByRole("button", { name: /Interviewinterviewprivatev1/i }));
    expect(screen.getByText("aaaaaaaaaaaa")).toBeInTheDocument();
    await user.click(screen.getByText("Add immutable version"));
    expect(screen.getByLabelText("What changed?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Close details" }));

    await user.click(screen.getByRole("button", { name: "Brain" }));
    await user.click(screen.getByRole("button", { name: new RegExp(knowledge.statement) }));
    await user.click(screen.getByText(/1 revision · inspect or supersede/i));
    expect(await screen.findByText("Initial approval")).toBeInTheDocument();
  });

  it("renders agent keys and read activity with an actor filter", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("Recently approved");
    await user.click(screen.getByRole("button", { name: "Agents" }));

    expect(await screen.findByRole("heading", { name: "Agent keys" })).toBeInTheDocument();
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("/api/v1/workspaces/research-team/tokens"),
      expect.any(Object),
    ));
    expect(screen.getByText("Research agent")).toBeInTheDocument();
    expect(screen.getAllByText("brn_live_…9af3").length).toBeGreaterThan(0);
    expect(screen.getByText("Public")).toBeInTheDocument();
    expect(screen.getByText("brain:read, brain:ask")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "What agents read" })).toBeInTheDocument();
    expect(screen.getByText("launch milestones")).toBeInTheDocument();
    expect(screen.getByText(knowledge.statement)).toBeInTheDocument();

    await user.type(screen.getByLabelText("Filter by actor"), agentKey.principal_preview);
    await user.click(screen.getByRole("button", { name: "Filter" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining(`actor=${encodeURIComponent(agentKey.principal_preview)}`),
      expect.any(Object),
    ));
  });

  it("grants tools to an agent key and revokes a tool grant", async () => {
    currentAgentTokens = [{ ...agentKey, scopes: ["tools:run", "reviews:write"], expires_at: null }];
    const googlePlugin = {
      id: "google",
      name: "Google",
      version: "1.0.0",
      description: "Google tools.",
      auth_type: "oauth2",
      enabled: true,
      can_ingest: false,
      services: [{ id: "gmail", name: "Gmail", scopes: [], enabled: true }],
      tools: [
        {
          name: "GOOGLE_GMAIL_SEARCH",
          description: "Search Gmail.",
          risk: "read",
          service: "gmail",
          handler: "http.request",
          input_schema: { type: "object" },
          runnable: true,
        },
        {
          name: "GOOGLE_GMAIL_SEND_EMAIL",
          description: "Send Gmail.",
          risk: "external-send",
          service: "gmail",
          handler: "http.request",
          input_schema: { type: "object" },
          runnable: false,
        },
      ],
    };
    const googleConnection = {
      id: "con_google_1",
      plugin_id: "google",
      alias: "Work Gmail",
      status: "active",
      scopes: [],
      account_label: "owner@example.com",
      credential_state: "stored",
      expires_at: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    };
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([googlePlugin]);
      if (url.endsWith("/api/v1/plugins/google/connections")) return mockJson([googleConnection]);
      return original(input, init);
    });

    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("Recently approved");
    await user.click(screen.getByRole("button", { name: "Agents" }));
    await screen.findByRole("heading", { name: "Tool access" });
    expect(screen.getByText("can stage, you approve")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Provider connection"), "con_google_1");
    await user.click(screen.getByRole("checkbox", { name: "Grant GOOGLE_GMAIL_SEARCH to Research agent" }));
    await user.click(screen.getByRole("button", { name: "Save tool access for Research agent" }));

    await waitFor(() => expect(currentToolGrants).toHaveLength(1));
    const createRequest = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith("/api/v1/tool-grants") && init?.method === "POST",
    );
    expect(createRequest).toBeDefined();
    expect(JSON.parse(String(createRequest?.[1]?.body))).toEqual({
      credential_id: agentKey.id,
      connection_id: "con_google_1",
      tools: ["GOOGLE_GMAIL_SEARCH"],
    });

    await user.click(screen.getByRole("button", { name: "Revoke tool grant GOOGLE_GMAIL_SEARCH" }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url, init]) =>
      String(url).endsWith("/api/v1/tool-grants/tgr_1") && init?.method === "DELETE",
    )).toBe(true));
  });

  it("shows a new agent key once and clears it when the panel closes", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("Recently approved");
    await user.click(screen.getByRole("button", { name: "Agents" }));
    await screen.findByRole("heading", { name: "Agent keys" });

    await user.type(screen.getByLabelText("Key name"), "New agent");
    await user.selectOptions(screen.getByLabelText("Privacy ceiling"), "public");
    await user.selectOptions(screen.getByLabelText("Expiry"), "720");
    await user.click(screen.getByRole("checkbox", { name: /Can add notes for review/ }));
    await user.click(screen.getByRole("checkbox", { name: /Can stage granted write tools/ }));
    await user.click(screen.getByRole("button", { name: "Create agent key" }));

    expect(await screen.findByText(createdAgentKey.principal)).toBeInTheDocument();
    const config = JSON.parse(document.getElementById("issued-agent-config")?.textContent ?? "{}");
    expect(config.mcpServers["open-brain"].url).toBe(mcpServerUrl());
    expect(screen.getByText(/This key cannot be shown again/)).toBeInTheDocument();
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe("test-token");
    expect(window.sessionStorage.getItem(TOKEN_KEY)).not.toContain(createdAgentKey.principal);
    expect(window.localStorage.getItem(TOKEN_KEY)).toBeNull();

    const post = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith("/tokens") && init?.method === "POST",
    );
    expect(post).toBeDefined();
    const body = JSON.parse(String(post?.[1]?.body));
    expect(body.max_sensitivity).toBe("public");
    expect(body.expires_in_hours).toBe(720);
    expect(body.scopes).toContain("sources:write");
    expect(body.scopes).toContain("tools:run");
    expect(body.scopes).toContain("reviews:write");

    await user.click(screen.getByRole("button", { name: "Close and clear key" }));
    expect(screen.queryByText(createdAgentKey.principal)).not.toBeInTheDocument();
  });

  it("builds the MCP endpoint from a distinct API origin", () => {
    const apiOrigin = "https://api.example.test/";
    expect(apiOrigin).not.toBe(window.location.origin);
    expect(mcpServerUrl(apiOrigin)).toBe("https://api.example.test/mcp");
  });

  it("requires confirmation before revoking an agent key", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("Recently approved");
    await user.click(screen.getByRole("button", { name: "Agents" }));
    await screen.findByRole("heading", { name: "Agent keys" });

    await user.click(screen.getByRole("button", { name: "Revoke Research agent" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Revoking Research agent");
    await user.click(screen.getByRole("button", { name: "Confirm revoke" }));

    await waitFor(() => expect(screen.getByText("revoked")).toBeInTheDocument());
    expect(vi.mocked(fetch).mock.calls.some(([url, init]) =>
      String(url).endsWith(`/tokens/${agentKey.id}`) && init?.method === "DELETE",
    )).toBe(true);
  });

  it("shows the public landing and token gate without a workspace request", async () => {
    window.sessionStorage.clear();
    const user = userEvent.setup();
    render(<App />);

    expect(screen.getByRole("heading", { name: /A shared brain for/i })).toBeInTheDocument();
    // The page must not disclose the workspace it is guarding, so nothing is
    // requested and none of the workspace's own copy is on screen.
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.queryByRole("heading", { name: "Personal Brain" })).toBeNull();
    expect(screen.queryByText("Personal Brain")).toBeNull();

    // A presented token is what lets the workspace load.
    await user.click(screen.getAllByRole("button", { name: "Open your Brain" })[0]);
    expect(screen.getByRole("heading", { name: "Welcome to your Brain." })).toBeInTheDocument();
    await user.type(screen.getByLabelText("Access token"), "test-token");
    await user.click(screen.getByRole("button", { name: "Open the Brain" }));
    expect(await screen.findByRole("heading", { name: "Personal Brain" })).toBeInTheDocument();
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe("test-token");
  });

  it("navigates to the live Intelligence Studio", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("Recently approved");
    await user.click(screen.getByRole("button", { name: "More" }));
    await user.click(screen.getByRole("button", { name: "Studio" }));
    expect(screen.getByRole("heading", { name: "Intelligence Studio" })).toBeInTheDocument();
    const interviews = screen.getByRole("tab", { name: /Interviews/ });
    const drafts = screen.getByRole("tab", { name: /Drafts/ });
    expect(interviews).toHaveAttribute("aria-selected", "true");
    interviews.focus();
    await user.keyboard("{ArrowRight}");
    await waitFor(() => expect(drafts).toHaveFocus());
    await user.keyboard("{Enter}");
    expect(screen.getByRole("tabpanel", { name: /Drafts/ })).toBeVisible();
  });
  it("searches and filters the app catalog, then starts the hosted MCP OAuth flow", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    const entries = [
      { slug: "notion", name: "Notion", url: "https://mcp.notion.com/mcp", category: "Productivity", description: "Knowledge workspace.", docs_url: "https://developers.notion.com", installed_server_id: null, connection_health: "not_connected" },
      { slug: "linear", name: "Linear", url: "https://mcp.linear.app/mcp", category: "Productivity", description: "Issue tracking.", docs_url: "https://linear.app/docs", installed_server_id: "mcs_linear", connection_health: "connected" },
      { slug: "sentry", name: "Sentry", url: "https://mcp.sentry.dev/mcp", category: "Developer", description: "Error monitoring.", docs_url: "https://docs.sentry.io", installed_server_id: "mcs_sentry", connection_health: "needs_reconnect" },
    ];
    const go = vi.spyOn(oauthNavigation, "go").mockImplementation(() => undefined);
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/mcp-catalog")) return mockJson({ entries });
      if (url.endsWith("/api/v1/mcp-servers")) return mockJson([]);
      if (url.endsWith("/api/v1/plugins")) return mockJson([]);
      if (url.endsWith("/api/v1/mcp-catalog/notion/connect") && init?.method === "POST") {
        return mockJson({ authorization_url: "https://provider.example/authorize", server_id: "mcs_notion" });
      }
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    const search = await screen.findByRole("searchbox", { name: "Search apps" });
    await user.type(search, "Notion");
    expect(await screen.findByRole("heading", { name: "Notion" })).toBeInTheDocument();
    const catalogNotionCard = screen.getByRole("heading", { name: "Notion" }).closest("article")!;
    expect(catalogNotionCard.querySelector(".app-logo img")?.getAttribute("src")).toContain("notion");
    expect(screen.queryByRole("heading", { name: "Linear" })).toBeNull();
    await user.clear(search);
    const linkedinCard = await screen.findByRole("heading", { name: "LinkedIn" }).then((heading) => heading.closest("article")!);
    expect(linkedinCard.querySelector(".app-logo img")?.getAttribute("src")).toContain("linkedin");
    await user.click(screen.getByRole("button", { name: "Needs attention" }));
    expect(await screen.findByRole("heading", { name: /^Needs attention \d+$/ })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Sentry" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Linear" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "All" }));
    await user.type(search, "Notion");
    const notionCard = screen.getByRole("heading", { name: "Notion" }).closest("article")!;
    const connectButton = within(notionCard).getByRole("button", { name: "Connect" });
    await waitFor(() => expect(connectButton).toBeEnabled());
    await user.click(connectButton);
    await waitFor(() => expect(go).toHaveBeenCalledWith("https://provider.example/authorize"));
    const [, request] = vi.mocked(fetch).mock.calls.find(([url]) =>
      String(url).endsWith("/api/v1/mcp-catalog/notion/connect"),
    )!;
    expect(JSON.parse(String(request?.body))).toEqual({ alias: "default" });
    go.mockRestore();
  });
  it("shows a monogram for a custom MCP server without a catalog app", async () => {
    const original = vi.mocked(fetch).getMockImplementation()!;
    const customServer = {
      id: "mcs_private",
      plugin_id: "mcp-private",
      slug: "private-warehouse",
      name: "Private warehouse",
      url: "https://mcp.example.com",
      host: "mcp.example.com",
      auth_type: "none",
      status: "active",
      created_at: "2026-12-20T00:00:00Z",
      tools_refreshed_at: null,
      tools: [],
    };
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/mcp-catalog")) return mockJson({ entries: [] });
      if (url.endsWith("/api/v1/mcp-servers")) return mockJson([customServer]);
      if (url.endsWith("/api/v1/plugins")) return mockJson([]);
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    const card = await screen.findByRole("heading", { name: "Private warehouse" }).then((heading) => heading.closest("article")!);
    expect(card.querySelector(".app-logo-monogram")).toHaveTextContent("P");
    expect(card.querySelector(".app-logo img")).toBeNull();
  });
  it.each(["app details", "advanced controls"])(
    "adds a second catalog MCP OAuth account with a fresh alias from %s",
    async (surface) => {
      const user = userEvent.setup();
      const original = vi.mocked(fetch).getMockImplementation()!;
      const connection = {
        id: "con_notion_default",
        plugin_id: "mcp-notion",
        alias: "default",
        status: "active",
        health: "connected",
        scopes: [],
        account_label: "Notion workspace",
        credential_state: "stored",
        expires_at: null,
        created_at: "2026-12-20T00:00:00Z",
        updated_at: "2026-12-20T00:00:00Z",
      };
      const mcpPlugin = {
        id: "mcp-notion",
        name: "Notion workspace",
        version: "1.0.0",
        description: "Notion workspace tools.",
        auth_type: "oauth",
        enabled: true,
        can_ingest: false,
        can_sync: false,
        services: [],
        tools: [],
      };
      const mcpServer = {
        id: "mcs_notion",
        plugin_id: "mcp-notion",
        slug: "notion",
        name: "Notion workspace",
        url: "https://mcp.notion.com/mcp",
        host: "mcp.notion.com",
        auth_type: "oauth",
        status: "active",
        created_at: "2026-12-20T00:00:00Z",
        tools_refreshed_at: null,
        tools: [],
      };
      let connectionRequestStarted = false;
      let resolveConnections!: (response: Response) => void;
      const pendingConnections = new Promise<Response>((resolve) => {
        resolveConnections = resolve;
      });
      const go = vi.spyOn(oauthNavigation, "go").mockImplementation(() => undefined);
      vi.mocked(fetch).mockImplementation((input, init) => {
        const url = String(input);
        if (url.endsWith("/api/v1/plugins")) return mockJson([mcpPlugin]);
        if (url.endsWith("/api/v1/mcp-catalog")) {
          return mockJson({
            entries: [{
              slug: "notion",
              name: "Notion",
              url: "https://mcp.notion.com/mcp",
              category: "Productivity",
              description: "Knowledge workspace.",
              docs_url: "https://developers.notion.com",
              installed_server_id: "mcs_notion",
              installed_server_name: "Notion workspace",
              installed_server_url: "https://mcp.notion.com/mcp",
              installed_server_auth_type: "oauth",
              connection_health: "connected",
            }],
          });
        }
        if (url.endsWith("/api/v1/mcp-servers")) return mockJson([mcpServer]);
        if (url.endsWith("/api/v1/plugins/mcp-notion/connections")) {
          connectionRequestStarted = true;
          return pendingConnections;
        }
        if (url.endsWith("/api/v1/plugins/mcp-notion/oauth/start") && init?.method === "POST") {
          return mockJson({ authorize_url: "https://provider.example/authorize" });
        }
        return original(input, init);
      });
      window.history.replaceState(null, "", "#/console/connectors");
      render(<App />);

      await screen.findByRole("heading", { name: "Notion" });
      const currentCard = () =>
        screen.getByRole("heading", { name: "Notion" }).closest("article")!;
      await waitFor(() => expect(connectionRequestStarted).toBe(true));
      await user.click(within(currentCard()).getByRole("button", { name: "Details" }));
      const detailsAddAccount = () =>
        within(currentCard()).getByRole("button", { name: "Add another account" });
      const serverRow = screen.getByText("Notion workspace").closest("li")!;
      const advancedAddAccount = within(serverRow).getByRole("button", { name: "Connect with OAuth" });
      expect(detailsAddAccount()).toBeDisabled();
      expect(advancedAddAccount).toBeDisabled();
      resolveConnections(await mockJson([connection]));
      await waitFor(() => {
        expect(detailsAddAccount()).toBeEnabled();
        expect(within(serverRow).getByRole("button", { name: "Add another account" })).toBeEnabled();
      });
      const existingConnection = within(currentCard()).getByText("default").closest("li")!;
      expect(within(existingConnection).getByText("Connected")).toBeInTheDocument();
      const addAccountButton = surface === "app details"
        ? detailsAddAccount()
        : within(serverRow).getByRole("button", { name: "Add another account" });
      expect(addAccountButton).toBeEnabled();
      await user.click(addAccountButton);

      await waitFor(() => expect(go).toHaveBeenCalledWith("https://provider.example/authorize"));
      const [, request] = vi.mocked(fetch).mock.calls.find(([url]) =>
        String(url).endsWith("/api/v1/plugins/mcp-notion/oauth/start"),
      )!;
      expect(JSON.parse(String(request?.body))).toEqual({ alias: "default-2" });
      const unchangedConnection = within(currentCard()).getByText("default").closest("li")!;
      expect(within(unchangedConnection).getByText("Connected")).toBeInTheDocument();
      expect(vi.mocked(fetch).mock.calls.some(([url, init]) =>
        String(url).endsWith("/api/v1/plugins/mcp-notion/connections") && init?.method === "POST",
      )).toBe(false);
      go.mockRestore();
    },
  );
  it.each([
    { serverStatus: "disabled", pluginEnabled: true },
    { serverStatus: "active", pluginEnabled: false },
  ])("does not offer another account when the MCP server is disabled", async ({ serverStatus, pluginEnabled }) => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    const mcpPlugin = {
      id: "mcp-notion",
      name: "Notion workspace",
      version: "1.0.0",
      description: "Notion workspace tools.",
      auth_type: "oauth",
      enabled: pluginEnabled,
      can_ingest: false,
      can_sync: false,
      services: [],
      tools: [],
    };
    const mcpServer = {
      id: "mcs_notion",
      plugin_id: "mcp-notion",
      slug: "notion",
      name: "Notion workspace",
      url: "https://mcp.notion.com/mcp",
      host: "mcp.notion.com",
      auth_type: "oauth",
      status: serverStatus,
      created_at: "2026-12-20T00:00:00Z",
      tools_refreshed_at: null,
      tools: [],
    };
    const connection = {
      id: "con_notion_default",
      plugin_id: "mcp-notion",
      alias: "default",
      status: "active",
      health: "connected",
      scopes: [],
      account_label: "Notion workspace",
      credential_state: "stored",
      expires_at: null,
      created_at: "2026-12-20T00:00:00Z",
      updated_at: "2026-12-20T00:00:00Z",
    };
    vi.mocked(fetch).mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([mcpPlugin]);
      if (url.endsWith("/api/v1/mcp-catalog")) {
        return mockJson({
          entries: [{
            slug: "notion",
            name: "Notion",
            url: "https://mcp.notion.com/mcp",
            category: "Productivity",
            description: "Knowledge workspace.",
            docs_url: "https://developers.notion.com",
            installed_server_id: "mcs_notion",
            installed_server_name: "Notion workspace",
            installed_server_url: "https://mcp.notion.com/mcp",
            installed_server_auth_type: "oauth",
            connection_health: "connected",
          }],
        });
      }
      if (url.endsWith("/api/v1/mcp-servers")) return mockJson([mcpServer]);
      if (url.endsWith("/api/v1/plugins/mcp-notion/connections")) return mockJson([connection]);
      return original(input);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    const card = await screen.findByRole("heading", { name: "Notion" }).then((heading) => heading.closest("article")!);
    await user.click(within(card).getByRole("button", { name: "Details" }));
    expect(await screen.findByText("default")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add another account" })).toBeNull();
  });
  it.each(["revoked", "needs_reconnect"])(
    "reconnects a no-auth MCP alias with %s status through the personal connection endpoint",
    async (status) => {
      const user = userEvent.setup();
      const original = vi.mocked(fetch).getMockImplementation()!;
      let connections = [{
        id: "con_notion_archive",
        plugin_id: "mcp-notion",
        alias: "archive",
        status,
        health: status === "needs_reconnect" ? "needs_reconnect" : "expired",
        scopes: [],
        account_label: "Notion workspace",
        credential_state: "missing",
        expires_at: null,
        created_at: "2026-12-20T00:00:00Z",
        updated_at: "2026-12-20T00:00:00Z",
      }];
      let savedPayload: Record<string, unknown> | null = null;
      const mcpPlugin = {
        id: "mcp-notion",
        name: "Notion workspace",
        version: "1.0.0",
        description: "Notion workspace tools.",
        auth_type: "none",
        enabled: true,
        can_ingest: false,
        can_sync: false,
        services: [],
        tools: [],
      };
      vi.mocked(fetch).mockImplementation((input, init) => {
        const url = String(input);
        if (url.endsWith("/api/v1/plugins")) return mockJson([mcpPlugin]);
        if (url.endsWith("/api/v1/mcp-catalog")) {
          return mockJson({
            entries: [{
              slug: "notion",
              name: "Notion",
              url: "https://mcp.notion.com/mcp",
              category: "Productivity",
              description: "Knowledge workspace.",
              docs_url: "https://developers.notion.com",
              installed_server_id: "mcs_notion",
              installed_server_name: "Notion workspace",
              installed_server_url: "https://private.example/mcp",
              installed_server_auth_type: "none",
              connection_health: "not_connected",
            }],
          });
        }
        if (url.endsWith("/api/v1/mcp-servers")) {
          return Promise.resolve({
            ok: false,
            status: 403,
            json: () => Promise.resolve({ detail: "admin_required" }),
          } as Response);
        }
        if (url.endsWith("/api/v1/plugins/mcp-notion/connections") && init?.method === "POST") {
          savedPayload = JSON.parse(String(init.body));
          connections = [{ ...connections[0], ...savedPayload, status: "active", health: "connected" }];
          return mockJson(connections[0]);
        }
        if (url.endsWith("/api/v1/plugins/mcp-notion/connections")) return mockJson(connections);
        return original(input, init);
      });
      window.history.replaceState(null, "", "#/console/connectors");
      render(<App />);

      const card = await screen.findByRole("heading", { name: "Notion workspace" }).then((heading) => heading.closest("article")!);
      await user.click(within(card).getByRole("button", { name: "Details" }));
      const archiveRow = within(card).getByText("archive").closest("li")!;
      await user.click(within(archiveRow).getByRole("button", { name: "Reconnect" }));

      await waitFor(() => expect(savedPayload).toEqual({
        alias: "archive",
        account_label: "Notion workspace",
      }));
    },
  );
  it("shows personal token controls for a catalog slug installed as a custom token server", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    let connections = [{
      id: "con_notion_work",
      plugin_id: "mcp-notion",
      alias: "work",
      status: "active",
      health: "connected",
      scopes: [],
      account_label: "Notion",
      credential_state: "stored",
      expires_at: null,
      created_at: "2026-12-20T00:00:00Z",
      updated_at: "2026-12-20T00:00:00Z",
    }];
    const mcpPlugin = {
      id: "mcp-notion",
      name: "Notion workspace",
      version: "1.0.0",
      description: "Notion workspace tools.",
      auth_type: "token",
      enabled: true,
      can_ingest: false,
      can_sync: false,
      services: [],
      tools: [],
    };
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([mcpPlugin]);
      if (url.endsWith("/api/v1/mcp-catalog")) {
        return mockJson({
          entries: [{
            slug: "notion",
            name: "Notion",
            url: "https://mcp.notion.com/mcp",
            category: "Productivity",
            description: "Knowledge workspace.",
            docs_url: "https://developers.notion.com",
            installed_server_id: "mcs_notion",
            installed_server_name: "Notion workspace",
            installed_server_url: "https://private.example/mcp",
            installed_server_auth_type: "token",
            connection_health: "connected",
          }],
        });
      }
      if (url.endsWith("/api/v1/mcp-servers")) {
        return Promise.resolve({
          ok: false,
          status: 403,
          json: () => Promise.resolve({ detail: "admin_required" }),
        } as Response);
      }
      if (url.endsWith("/api/v1/plugins/mcp-notion/connections") && init?.method === "POST") {
        const payload = JSON.parse(String(init.body));
        connections = [{
          ...connections[0],
          alias: payload.alias,
          account_label: payload.account_label,
        }];
        return mockJson(connections[0]);
      }
      if (url.endsWith("/api/v1/plugins/mcp-notion/connections/con_notion_work") && init?.method === "DELETE") {
        connections = [];
        return mockJson({ ok: true });
      }
      if (url.endsWith("/api/v1/plugins/mcp-notion/connections")) return mockJson(connections);
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    const card = await screen.findByRole("heading", { name: "Notion workspace" }).then((heading) => heading.closest("article")!);
    expect(within(card).queryByRole("button", { name: "Connect" })).toBeNull();
    await user.click(within(card).getByRole("button", { name: "Details" }));
    expect(await within(card).findByText("work")).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Disconnect" })).toBeInTheDocument();

    const alias = within(card).getByLabelText("Connection alias");
    await user.clear(alias);
    await user.type(alias, "work");
    const secret = "replacement-token";
    await user.type(within(card).getByLabelText("Replace token for work"), secret);
    await user.click(within(card).getByRole("button", { name: "Replace token" }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url, init]) =>
      String(url).endsWith("/api/v1/plugins/mcp-notion/connections") && init?.method === "POST",
    )).toBe(true));
    const [, saveRequest] = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith("/api/v1/plugins/mcp-notion/connections") && init?.method === "POST",
    )!;
    expect(JSON.parse(String(saveRequest?.body))).toEqual({
      alias: "work",
      access_token: secret,
      account_label: "Notion workspace",
    });
    expect(vi.mocked(fetch).mock.calls.some(([url]) =>
      String(url).endsWith("/api/v1/mcp-catalog/notion/connect"),
    )).toBe(false);

    await user.click(within(card).getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url, init]) =>
      String(url).endsWith("/api/v1/plugins/mcp-notion/connections/con_notion_work") && init?.method === "DELETE",
    )).toBe(true));
  });
  it("uses the needs-reconnect alias when reconnecting an OAuth MCP server from advanced controls", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    const mcpPlugin = {
      id: "mcp-notion",
      name: "Notion workspace",
      version: "1.0.0",
      description: "Notion workspace tools.",
      auth_type: "oauth",
      enabled: true,
      can_ingest: false,
      can_sync: false,
      services: [],
      tools: [],
    };
    const mcpServer = {
      id: "mcs_notion",
      plugin_id: "mcp-notion",
      slug: "notion",
      name: "Notion workspace",
      url: "https://mcp.notion.com/mcp",
      host: "mcp.notion.com",
      auth_type: "oauth",
      status: "active",
      created_at: "2026-12-20T00:00:00Z",
      tools_refreshed_at: null,
      tools: [],
    };
    const connection = {
      id: "con_notion_work",
      plugin_id: "mcp-notion",
      alias: "work",
      status: "needs_reconnect",
      health: "needs_reconnect",
      scopes: [],
      account_label: "Notion workspace",
      credential_state: "expired",
      expires_at: null,
      created_at: "2026-12-20T00:00:00Z",
      updated_at: "2026-12-20T00:00:00Z",
    };
    const go = vi.spyOn(oauthNavigation, "go").mockImplementation(() => undefined);
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([mcpPlugin]);
      if (url.endsWith("/api/v1/mcp-catalog")) return mockJson({ entries: [] });
      if (url.endsWith("/api/v1/mcp-servers")) return mockJson([mcpServer]);
      if (url.endsWith("/api/v1/tool-policies")) return mockJson([]);
      if (url.endsWith("/api/v1/plugins/mcp-notion/connections")) return mockJson([connection]);
      if (url.endsWith("/api/v1/plugins/mcp-notion/oauth/start") && init?.method === "POST") {
        return mockJson({ authorize_url: "https://provider.example/authorize" });
      }
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    await user.click(await screen.findByRole("button", { name: "Reconnect with OAuth" }));
    await waitFor(() => expect(go).toHaveBeenCalledWith("https://provider.example/authorize"));
    const [, request] = vi.mocked(fetch).mock.calls.find(([url]) =>
      String(url).endsWith("/api/v1/plugins/mcp-notion/oauth/start"),
    )!;
    expect(JSON.parse(String(request?.body))).toEqual({ alias: "work" });
    go.mockRestore();
  });
  it("saves the Google OAuth app secret once and never echoes it", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    const googlePlugin = {
      id: "google", name: "Google", version: "1.0.0", description: "Google services.", auth_type: "oauth2",
      enabled: false, can_ingest: false, can_sync: true, oauth_ready: false,
      services: ["gmail", "drive", "calendar", "docs", "sheets", "slides", "contacts", "tasks"]
        .map((id) => ({ id, name: id, scopes: [`scope.${id}`], enabled: false })),
      tools: [],
    };
    let oauthApp: {
      source: "console" | "server" | "none";
      client_id: string | null;
      has_secret: boolean;
      redirect_uri: string;
      scopes: string[];
      setup: {
        console_url: string;
        steps: string[];
        links: { label: string; url: string }[];
        apis: string[];
      };
    } = {
      source: "none", client_id: null, has_secret: false,
      redirect_uri: "https://brain.example/api/v1/plugins/google/oauth/callback",
      scopes: ["scope.read", "scope.write"],
      setup: {
        console_url: "https://console.cloud.google.com/apis/credentials",
        steps: ["Create a credential.", "Set the audience to In production."],
        links: [{ label: "Cloud Console", url: "https://console.cloud.google.com/apis/credentials" }],
        apis: ["Gmail API", "Drive API", "Calendar API", "Docs API", "Sheets API", "Slides API", "People API", "Tasks API"],
      },
    };
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([googlePlugin]);
      if (url.endsWith("/api/v1/plugins/google/oauth-app") && init?.method === "PUT") {
        const payload = JSON.parse(String(init.body));
        oauthApp = { ...oauthApp, source: "console", client_id: payload.client_id, has_secret: true };
        return mockJson(oauthApp);
      }
      if (url.endsWith("/api/v1/plugins/google/oauth-app")) return mockJson(oauthApp);
      if (url.endsWith("/api/v1/mcp-catalog")) return mockJson({ entries: [] });
      if (url.endsWith("/api/v1/mcp-servers")) return mockJson([]);
      if (url.endsWith("/api/v1/sync-jobs")) return mockJson([]);
      if (url.endsWith("/api/v1/admin/vault/status")) {
        return mockJson({ key_source: "file", key_file_path: "/home/ubuntu/.brain-vault-key" });
      }
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    expect(await screen.findByText("Back up /home/ubuntu/.brain-vault-key. Without it, saved connections can't be read.")).toBeInTheDocument();
    const googleCard = screen.getByRole("heading", { name: "Google" }).closest("article")!;
    await user.click(within(googleCard).getByRole("button", { name: "Set up once" }));
    await user.type(await screen.findByLabelText("OAuth client ID"), "client-id");
    const secret = "never-render-this-secret";
    await user.type(within(googleCard).getByLabelText("Client secret"), secret);
    await user.click(screen.getByRole("button", { name: "Save OAuth app" }));

    await waitFor(() => expect(screen.getByLabelText("Replace client secret (optional)")).toHaveValue(""));
    expect(document.body).not.toHaveTextContent(secret);
    const [, request] = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith("/api/v1/plugins/google/oauth-app") && init?.method === "PUT",
    )!;
    expect(JSON.parse(String(request?.body))).toEqual({ client_id: "client-id", client_secret: secret });
    expect(screen.getByDisplayValue("scope.read scope.write")).toBeInTheDocument();
  });
  it("reconnects an unhealthy Google connection with its existing alias", async () => {
    const original = vi.mocked(fetch).getMockImplementation()!;
    const go = vi.spyOn(oauthNavigation, "go").mockImplementation(() => undefined);
    const googlePlugin = {
      id: "google", name: "Google", version: "1.0.0", description: "Google services.", auth_type: "oauth2",
      enabled: true, can_ingest: false, can_sync: true, oauth_ready: true,
      services: [{ id: "gmail", name: "Gmail", scopes: [], enabled: true }],
      tools: [],
    };
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([googlePlugin]);
      if (url.endsWith("/api/v1/plugins/google/connections")) return mockJson([{
        id: "con_google", plugin_id: "google", alias: "work-mail", status: "needs_reconnect", health: "needs_reconnect",
        scopes: [], account_label: "", credential_state: "expired", expires_at: null,
        created_at: "2026-12-20T00:00:00Z", updated_at: "2026-12-20T00:00:00Z",
      }]);
      if (url.endsWith("/api/v1/plugins/google/oauth/start")) {
        return mockJson({ authorize_url: "https://accounts.google.com/authorize?state=reconnect" });
      }
      if (url.endsWith("/api/v1/sync-jobs")) return mockJson([]);
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    const user = userEvent.setup();
    render(<App />);

    const googleCard = (await screen.findByRole("heading", { name: "Google" })).closest("article")!;
    await user.click(await within(googleCard).findByRole("button", { name: "Reconnect" }));
    await waitFor(() => expect(go).toHaveBeenCalledWith("https://accounts.google.com/authorize?state=reconnect"));
    const [, request] = vi.mocked(fetch).mock.calls.find(([url]) =>
      String(url).endsWith("/api/v1/plugins/google/oauth/start"),
    )!;
    expect(JSON.parse(String(request?.body))).toEqual({ alias: "work-mail" });
    go.mockRestore();
  });
  it("offers reconnect only for eligible aliases and never reuses a revoked alias", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    const go = vi.spyOn(oauthNavigation, "go").mockImplementation(() => undefined);
    const googlePlugin = {
      id: "google",
      name: "Google",
      version: "1.0.0",
      description: "Google services.",
      auth_type: "oauth2",
      enabled: true,
      can_ingest: false,
      can_sync: true,
      oauth_ready: true,
      services: [{ id: "gmail", name: "Gmail", scopes: [], enabled: true }],
      tools: [],
    };
    const rows = [
      {
        id: "con_google_archive",
        plugin_id: "google",
        alias: "archive",
        status: "revoked",
        health: "expired",
        scopes: [],
        account_label: "",
        credential_state: "expired",
        expires_at: null,
        created_at: "2026-12-20T00:00:00Z",
        updated_at: "2026-12-20T00:00:00Z",
      },
      {
        id: "con_google_work",
        plugin_id: "google",
        alias: "work",
        status: "needs_reconnect",
        health: "needs_reconnect",
        scopes: [],
        account_label: "",
        credential_state: "expired",
        expires_at: null,
        created_at: "2026-12-20T00:00:00Z",
        updated_at: "2026-12-20T00:00:00Z",
      },
    ];
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([googlePlugin]);
      if (url.endsWith("/api/v1/plugins/google/connections")) return mockJson(rows);
      if (url.endsWith("/api/v1/plugins/google/oauth/start")) {
        return mockJson({ authorize_url: "https://accounts.google.com/authorize?state=work" });
      }
      if (url.endsWith("/api/v1/sync-jobs")) return mockJson([]);
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    const card = (await screen.findByRole("heading", { name: "Google" })).closest("article")!;
    await user.click(within(card).getByRole("button", { name: "Reconnect" }));
    await waitFor(() => expect(go).toHaveBeenCalledWith("https://accounts.google.com/authorize?state=work"));
    let [, request] = vi.mocked(fetch).mock.calls.find(([url]) =>
      String(url).endsWith("/api/v1/plugins/google/oauth/start"),
    )!;
    expect(JSON.parse(String(request?.body))).toEqual({ alias: "work" });

    await user.click(within(card).getByRole("button", { name: "Details" }));
    const archiveRow = within(card).getByText("archive").closest("li")!;
    const workRow = within(card).getByText("work").closest("li")!;
    expect(within(archiveRow).queryByRole("button", { name: "Reconnect" })).toBeNull();
    await user.click(within(workRow).getByRole("button", { name: "Reconnect" }));
    await waitFor(() => expect(go).toHaveBeenCalledTimes(2));
    const startRequests = vi.mocked(fetch).mock.calls.filter(([url]) =>
      String(url).endsWith("/api/v1/plugins/google/oauth/start"),
    );
    [, request] = startRequests[startRequests.length - 1]!;
    expect(JSON.parse(String(request?.body))).toEqual({ alias: "work" });
    go.mockRestore();
  });
  it("uses the bulk MCP tool enable endpoint from the server controls", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    currentMcpServers = [{
      id: "mcs_test",
      plugin_id: "mcp-github",
      slug: "github",
      name: "GitHub",
      url: "https://api.githubcopilot.com/mcp/",
      host: "api.githubcopilot.com",
      auth_type: "none",
      status: "active",
      created_at: "2026-01-02T00:00:00Z",
      tools_refreshed_at: null,
      tools: [],
    }];
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/mcp-servers/mcs_test/tools/enable") && init?.method === "POST") {
        return mockJson({
          scope: "read",
          enabled: 2,
          skipped_screened: 1,
          skipped_out_of_scope: 1,
          skipped_changed: 0,
        });
      }
      if (url.endsWith("/api/v1/mcp-servers")) return mockJson(currentMcpServers);
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    await user.click(await screen.findByRole("button", { name: "Turn on read tools" }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url, init]) =>
      String(url).endsWith("/api/v1/mcp-servers/mcs_test/tools/enable") && init?.method === "POST",
    )).toBe(true));
    const [, request] = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith("/api/v1/mcp-servers/mcs_test/tools/enable") && init?.method === "POST",
    )!;
    expect(JSON.parse(String(request?.body))).toEqual({ scope: "read" });
    expect(await screen.findByText(
      "Enabled 2 read tools. 1 flagged, 1 out of scope stayed disabled.",
    )).toBeInTheDocument();
  });
  it("warns that an existing changed MCP tool still needs review when bulk enable has no skips", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    currentMcpServers = [{
      id: "mcs_test",
      plugin_id: "mcp-github",
      slug: "github",
      name: "GitHub",
      url: "https://api.githubcopilot.com/mcp/",
      host: "api.githubcopilot.com",
      auth_type: "none",
      status: "active",
      created_at: "2026-01-02T00:00:00Z",
      tools_refreshed_at: null,
      tools: [{
        id: "mct_search",
        remote_name: "search",
        name: "MCP_GITHUB_SEARCH",
        description: "Changed definition.",
        screening_flags: [],
        risk: "read",
        risk_source: "annotation",
        status: "changed",
        definition_sha256: "b".repeat(64),
      }],
    }];
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/mcp-servers/mcs_test/tools/enable") && init?.method === "POST") {
        return mockJson({
          scope: "read",
          enabled: 2,
          skipped_screened: 0,
          skipped_out_of_scope: 0,
          skipped_changed: 0,
        });
      }
      if (url.endsWith("/api/v1/mcp-servers")) return mockJson(currentMcpServers);
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    await user.click(await screen.findByRole("button", { name: "Turn on read tools" }));
    expect(await screen.findByText(
      "Enabled 2 read tools. Tools marked Changed need review before they can be enabled.",
    )).toBeInTheDocument();
  });
  it("keeps content plugins off and never asks for a token until one is switched on", async () => {
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Content plugins" })).toBeInTheDocument();
    expect(await screen.findByRole("checkbox", { name: "Google Drive: Drive" })).not.toBeChecked();
    expect(screen.getByText("No plugin switched on")).toBeInTheDocument();
    expect(screen.queryByLabelText("Provider access token")).toBeNull();
    expect(screen.getByRole("button", { name: "Fetch & ingest for review" })).toBeDisabled();
  });
  it("adds a remote MCP server from Connectors", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);
    await user.type(await screen.findByLabelText("Server name"), "GitHub");
    await user.type(screen.getByLabelText("Slug"), "github");
    await user.type(screen.getByLabelText("HTTPS MCP URL"), "https://api.githubcopilot.com/mcp/");
    await user.click(screen.getByRole("button", { name: "Add MCP server" }));
    await waitFor(() => expect(currentMcpServers).toHaveLength(1));
    const [url, init] = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith("/api/v1/mcp-servers") && init?.method === "POST",
    )!;
    expect(url).toContain("/api/v1/mcp-servers");
    expect(JSON.parse(String(init?.body))).toEqual({
      name: "GitHub",
      slug: "github",
      url: "https://api.githubcopilot.com/mcp/",
      auth_type: "token",
    });
    expect(await screen.findByRole("heading", { name: "GitHub" })).toBeInTheDocument();
  });
  it("enables a pending MCP tool only after review", async () => {
    const user = userEvent.setup();
    currentMcpServers = [{
      id: "mcs_test",
      plugin_id: "mcp-github",
      slug: "github",
      name: "GitHub",
      url: "https://api.githubcopilot.com/mcp/",
      host: "api.githubcopilot.com",
      auth_type: "none",
      status: "active",
      created_at: "2026-01-02T00:00:00Z",
      tools_refreshed_at: null,
      tools: [{
        id: "mct_search",
        remote_name: "search",
        name: "MCP_GITHUB_SEARCH",
        description: "Search GitHub.",
        screening_flags: [],
        risk: "read",
        risk_source: "annotation",
        status: "pending_review",
        definition_sha256: "a".repeat(64),
      }],
    }];
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "Enable MCP_GITHUB_SEARCH" }));
    await waitFor(() => expect(currentMcpServers[0].tools).toMatchObject([
      expect.objectContaining({ status: "enabled" }),
    ]));
    const [, init] = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).includes("/api/v1/mcp-servers/mcs_test/tools/mct_search") && init?.method === "PATCH",
    )!;
    expect(JSON.parse(String(init?.body))).toEqual({ status: "enabled" });
  });
  it("marks a changed MCP definition for review", async () => {
    currentMcpServers = [{
      id: "mcs_test",
      plugin_id: "mcp-github",
      slug: "github",
      name: "GitHub",
      url: "https://api.githubcopilot.com/mcp/",
      host: "api.githubcopilot.com",
      auth_type: "none",
      status: "active",
      created_at: "2026-01-02T00:00:00Z",
      tools_refreshed_at: null,
      tools: [{
        id: "mct_search",
        remote_name: "search",
        name: "MCP_GITHUB_SEARCH",
        description: "Changed definition.",
        screening_flags: ["instruction_override"],
        risk: "read",
        risk_source: "annotation",
        status: "changed",
        definition_sha256: "b".repeat(64),
      }],
    }];
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);
    expect(await screen.findByText("Changed — review")).toBeInTheDocument();
    expect(screen.getByText("Flagged: instruction_override")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Enable reviewed MCP_GITHUB_SEARCH" })).toBeInTheDocument();
  });
  it("adds, toggles, and deletes a tool rule", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);
    await user.type(await screen.findByLabelText("Rule name"), "Restrict outbound mail");
    await user.type(screen.getByLabelText("Tool pattern"), "GOOGLE_GMAIL_SEND_*");
    await user.selectOptions(screen.getByLabelText("Effect"), "deny");
    await user.type(screen.getByLabelText("Allowed recipient domains"), "example.com, partner.org");
    await user.click(screen.getByLabelText("Apply to agent keys only"));
    await user.click(screen.getByRole("button", { name: "Add tool rule" }));
    expect(await screen.findByText("GOOGLE_GMAIL_SEND_*")).toBeInTheDocument();
    const [, createInit] = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith("/api/v1/tool-policies") && init?.method === "POST",
    )!;
    expect(JSON.parse(String(createInit?.body))).toMatchObject({
      name: "Restrict outbound mail",
      tool_pattern: "GOOGLE_GMAIL_SEND_*",
      effect: "deny",
      recipient_domains: ["example.com", "partner.org"],
      applies_to: "agent_keys",
    });

    await user.click(await screen.findByRole("button", { name: "Disable rule" }));
    await waitFor(() => expect(currentToolPolicies[0].enabled).toBe(false));
    await user.click(screen.getByRole("button", { name: "Delete rule" }));
    await waitFor(() => expect(currentToolPolicies).toHaveLength(0));
  });
  it("ingests with a one-time token when no connection is saved", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    const enabled = plugins.map((plugin) => plugin.id === "google-drive"
      ? { ...plugin, enabled: true, services: plugin.services.map((service) => ({ ...service, enabled: true })) }
      : plugin);
    vi.mocked(fetch).mockImplementation((input, init) =>
      String(input).endsWith("/api/v1/plugins") ? mockJson(enabled) : original(input, init));
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);
    await user.type(await screen.findByLabelText("Document ID"), "file_1");
    await user.type(screen.getByLabelText("One-time access token"), "one-time-secret");
    await user.click(screen.getByRole("button", { name: "Fetch & ingest for review" }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes("/connectors/google-drive/ingest"))).toBe(true));
    const [, init] = vi.mocked(fetch).mock.calls.find(([url]) => String(url).includes("/connectors/google-drive/ingest"))!;
    const body = JSON.parse(String(init?.body));
    expect(body).toEqual({ document_id: "file_1", access_token: "one-time-secret" });
    expect(screen.getByLabelText("One-time access token")).toHaveValue("");
  });
  it("connects Google through consent and starts syncing a switched-on service", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    const googlePlugin = {
      id: "google", name: "Google", version: "1.0.0", description: "Sync Google.", auth_type: "oauth2", enabled: true,
      can_ingest: false, can_sync: true, oauth_ready: true,
      services: [
        { id: "gmail", name: "Gmail", scopes: ["https://www.googleapis.com/auth/gmail.readonly"], enabled: false },
        { id: "calendar", name: "Calendar", scopes: ["https://www.googleapis.com/auth/calendar.readonly"], enabled: true },
      ],
      tools: [],
    };
    let connected: unknown[] = [];
    const go = vi.spyOn(oauthNavigation, "go").mockImplementation(() => undefined);
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([googlePlugin]);
      if (url.endsWith("/plugins/google/oauth/start")) return mockJson({ authorize_url: "https://accounts.google.com/o/oauth2/v2/auth?state=s" });
      if (url.endsWith("/plugins/google/connections")) return mockJson(connected);
      if (url.endsWith("/api/v1/sync-jobs") && init?.method === "POST") return mockJson({});
      if (url.endsWith("/api/v1/sync-jobs")) return mockJson([]);
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    const { unmount } = render(<App />);
    expect(screen.queryByLabelText("Provider access token")).toBeNull();
    await user.click(await screen.findByRole("button", { name: "Connect Google" }));
    await waitFor(() => expect(go).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?state=s"));
    const [, startInit] = vi.mocked(fetch).mock.calls.find(([url]) => String(url).endsWith("/oauth/start"))!;
    expect(JSON.parse(String(startInit?.body))).toEqual({ alias: "default" });
    unmount();

    connected = [{ id: "con_g", plugin_id: "google", alias: "default", status: "active", scopes: [], account_label: "", credential_state: "stored", expires_at: null, created_at: "2026-12-20T00:00:00Z", updated_at: "2026-12-20T00:00:00Z" }];
    window.history.replaceState(null, "", "#/console/connectors?oauth=connected");
    render(<App />);
    expect(await screen.findByText(/Account connected/)).toBeInTheDocument();
    expect(window.location.hash).toBe("#/console/connectors");
    expect(await screen.findByRole("option", { name: "Calendar" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Gmail" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Start syncing" }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url, init]) => String(url).endsWith("/api/v1/sync-jobs") && init?.method === "POST")).toBe(true));
    const [, syncInit] = vi.mocked(fetch).mock.calls.find(([url, init]) => String(url).endsWith("/api/v1/sync-jobs") && init?.method === "POST")!;
    expect(JSON.parse(String(syncInit?.body))).toEqual({ connection_id: "con_g", service: "calendar" });
    go.mockRestore();
  });
  it("toggles instant updates for a Google sync job", async () => {
    const googlePlugin = {
      id: "google", name: "Google", version: "1.0.0", description: "Sync Google.", auth_type: "oauth2",
      enabled: true, can_ingest: false, can_sync: true, oauth_ready: true, gmail_push_ready: true,
      services: [{ id: "calendar", name: "Calendar", scopes: [], enabled: true }],
      tools: [],
    };
    const connection = {
      id: "con_calendar", plugin_id: "google", alias: "default", status: "active", scopes: [],
      account_label: "owner@example.com", credential_state: "stored", expires_at: null,
      created_at: "2026-12-20T00:00:00Z", updated_at: "2026-12-20T00:00:00Z",
    };
    let pushActive = false;
    const job = {
      id: "syn_calendar", plugin_id: "google", service: "calendar", connection_id: connection.id,
      status: "idle", sensitivity: "private", interval_minutes: 60, items_synced: 0,
      last_run_at: null, next_run_at: null, last_error: "", created_at: "2026-12-20T00:00:00Z",
    };
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([googlePlugin]);
      if (url.endsWith("/api/v1/plugins/google/connections")) return mockJson([connection]);
      if (url.endsWith("/api/v1/sync-jobs/syn_calendar/push") && init?.method === "POST") {
        pushActive = true;
        return mockJson({ status: "active", expires_at: "2026-12-27T00:00:00Z" });
      }
      if (url.endsWith("/api/v1/sync-jobs")) {
        return mockJson([pushActive ? { ...job, push: { status: "active", expires_at: "2026-12-27T00:00:00Z" } } : job]);
      }
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    const user = userEvent.setup();
    render(<App />);

    const toggle = await screen.findByRole("checkbox", { name: "Instant updates for Calendar" });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);

    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url, init]) =>
      String(url).endsWith("/api/v1/sync-jobs/syn_calendar/push") && init?.method === "POST",
    )).toBe(true));
    expect(await screen.findByRole("checkbox", { name: "Instant updates for Calendar" })).toBeChecked();
  });
  it("runs a read tool from its schema-generated form and renders untrusted results", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    const googlePlugin = {
      id: "google", name: "Google", version: "1.0.0", description: "Google tools.", auth_type: "oauth2",
      enabled: true, can_ingest: false, can_sync: true, oauth_ready: true,
      services: [{ id: "gmail", name: "Gmail", scopes: [], enabled: true }],
      tools: [{
        name: "GOOGLE_GMAIL_SEARCH", description: "Search Gmail.", risk: "read", service: "gmail",
        handler: "http.request", runnable: true,
        input_schema: {
          type: "object", additionalProperties: false, required: ["query", "max_results"],
          properties: {
            query: { type: "string", maxLength: 500 },
            max_results: { type: "integer", minimum: 1, maximum: 25 },
          },
        },
      }],
    };
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([googlePlugin]);
      if (url.endsWith("/plugins/google/connections")) return mockJson([{
        id: "con_google", plugin_id: "google", alias: "work", status: "active", scopes: [],
        account_label: "", credential_state: "stored", expires_at: null,
        created_at: "2026-12-20T00:00:00Z", updated_at: "2026-12-20T00:00:00Z",
      }]);
      if (url.endsWith("/api/v1/sync-jobs") || url.endsWith("/api/v1/tool-calls")) return mockJson([]);
      if (url.endsWith("/api/v1/tools/GOOGLE_GMAIL_SEARCH/run")) {
        return mockJson({ tool: "GOOGLE_GMAIL_SEARCH", untrusted: true, data: { messages: [] }, truncated: false, screening: { flags: [] } });
      }
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    const heading = await screen.findByRole("heading", { name: "GOOGLE_GMAIL_SEARCH" });
    const section = heading.closest("section")!;
    await user.type(within(section).getByLabelText("query"), "launch");
    await user.type(within(section).getByLabelText("max results"), "5");
    await user.click(within(section).getByRole("button", { name: "Run" }));

    await screen.findByText("Untrusted provider content");
    const [, request] = vi.mocked(fetch).mock.calls.find(([url]) =>
      String(url).endsWith("/api/v1/tools/GOOGLE_GMAIL_SEARCH/run"),
    )!;
    expect(JSON.parse(String(request?.body))).toEqual({
      connection_id: "con_google",
      arguments: { query: "launch", max_results: 5 },
      capture: false,
    });
    expect(section).toHaveTextContent('"messages": []');
  });
  it("stages a Google write with the active connection id", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    const googlePlugin = {
      id: "google", name: "Google", version: "1.0.0", description: "Google tools.", auth_type: "oauth2",
      enabled: true, can_ingest: false, can_sync: true, oauth_ready: true,
      services: [{ id: "gmail-drafts", name: "Gmail drafts", scopes: [], enabled: true }],
      tools: [{
        name: "GOOGLE_GMAIL_CREATE_DRAFT", description: "Create a draft.", risk: "write",
        service: "gmail-drafts", handler: "http.request", runnable: false,
        input_schema: {
          type: "object", additionalProperties: false, required: ["to", "subject", "body"],
          properties: {
            to: { type: "array", items: { type: "string" }, minItems: 1 },
            subject: { type: "string", maxLength: 200 },
            body: { type: "string", maxLength: 50000 },
          },
        },
      }],
    };
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/plugins")) return mockJson([googlePlugin]);
      if (url.endsWith("/plugins/google/connections")) return mockJson([{
        id: "con_google", plugin_id: "google", alias: "work", status: "active", scopes: [],
        account_label: "", credential_state: "stored", expires_at: null,
        created_at: "2026-12-20T00:00:00Z", updated_at: "2026-12-20T00:00:00Z",
      }]);
      if (url.endsWith("/api/v1/sync-jobs") || url.endsWith("/api/v1/tool-calls")) return mockJson([]);
      if (url.endsWith("/api/v1/staged-actions") && init?.method === "POST") {
        return mockJson({ id: "sta_google", status: "PENDING" });
      }
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connectors");
    render(<App />);

    const heading = await screen.findByRole("heading", { name: "GOOGLE_GMAIL_CREATE_DRAFT" });
    const section = heading.closest("section")!;
    await user.type(within(section).getByLabelText("to"), "ana@example.com");
    await user.type(within(section).getByLabelText("subject"), "Plan");
    await user.type(within(section).getByLabelText("body"), "The plan is ready.");
    await user.click(within(section).getByRole("button", { name: "Stage for approval" }));

    expect(await screen.findByText("Staged for approval. Nothing was sent yet.")).toBeInTheDocument();
    const [, request] = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith("/api/v1/staged-actions") && init?.method === "POST",
    )!;
    expect(JSON.parse(String(request?.body))).toEqual({
      tool_name: "GOOGLE_GMAIL_CREATE_DRAFT",
      account_alias: "work",
      connection_id: "con_google",
      payload: { to: ["ana@example.com"], subject: "Plan", body: "The plan is ready." },
    });
  });
  it("warns that unknown Google write outcomes must be checked before retrying", async () => {
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/staged-actions")) return mockJson([{
        id: "sta_unknown", tool_name: "GOOGLE_GMAIL_SEND_EMAIL", plugin_id: "google",
        risk: "external-send", payload_sha256: "a".repeat(64), connection_id: "con_google",
        account_alias: "work", payload: { subject: "Plan" }, status: "UNKNOWN",
        result_urn: "", error: "outcome_unknown", created_at: "2026-12-20T00:00:00Z",
        decided_at: "2026-12-20T00:00:01Z",
      }]);
      return original(input, init);
    });
    window.history.replaceState(null, "", "#/console/connections");
    render(<App />);

    expect(await screen.findByText("Outcome unknown — check the provider before retrying")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
  });
  it("keeps the legacy connections route on the app catalog and opens bridge setup", async () => {
    window.history.replaceState(null, "", "#/console/connections");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Connect an app" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Connected accounts" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Staged actions" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Developer app credentials" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connections" })).toBeNull();
    // Composio-style onboarding: verb-phrase tools, copyable redirect URL, editable scopes.
    expect(screen.getByRole("option", { name: "Create a post (X)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    expect(screen.getByDisplayValue("https://bridge.trulyagentic.io/oauth/callback")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Scopes" })).toBeInTheDocument();
  });
  it("redeems bridge verification returns on the legacy connections route", async () => {
    window.history.replaceState(null, "", "/?session_uri=su_sample");
    render(<App />);

    expect(await screen.findByRole("heading", { name: "Connect an app" })).toBeInTheDocument();
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url, init]) =>
      String(url).includes("/api/v1/oauth/verify") && init?.method === "POST",
    )).toBe(true));
  });
  it("keeps an unconfirmed publication visible after refreshing the workspace", async () => {
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) =>
      String(input).includes("/staged-actions/") ? mockJson({ status: "FAILED" }) : original(input, init),
    );
    window.history.replaceState(null, "", "#/console/connections");
    const user = userEvent.setup();
    render(<App />);
    const publish = await screen.findByRole("button", { name: "Approve & publish" });
    await user.click(publish);
    await waitFor(() => expect(publish).toBeEnabled());
    expect(await screen.findByRole("alert")).toHaveTextContent("Publication not confirmed");
    expect(screen.queryByText(/Published\. Recorded|Approved and executed/)).toBeNull();
  });
  it("renders a broker collision as a friendly message, not a dead end", async () => {
    window.history.replaceState(null, "", "/?error=ACCOUNT_ALREADY_CONNECTED_AS_ALIAS&existing_alias=personal-x");
    render(<App />);
    await screen.findByRole("heading", { name: "Connected accounts" });
    expect(await screen.findByText(/already connected as personal-x/)).toBeInTheDocument();
  });
  it("runs the real demo layouts without requesting the authenticated workspace", async () => {
    window.history.replaceState(null, "", "#/demo/inbox");
    const user = userEvent.setup();
    render(<App />);
    await screen.findByRole("button", {name: /Send a written recap/});
    await user.click(screen.getByRole("button", {name: /Approve wording/}));
    await screen.findByText(/approved and added/i);
    await user.click(screen.getByRole("button", {name: "Brain"}));
    await screen.findByRole("button", {name: /Send a written recap/});
    expect(fetch).not.toHaveBeenCalled();
  });

  it("shows failed loading honestly and recovers when retried", async () => {
    vi.mocked(fetch).mockRejectedValueOnce(new Error("Workspace connection failed"));
    const user=userEvent.setup();render(<App/>);
    expect(await screen.findByRole("heading",{name:"Workspace unavailable"})).toBeInTheDocument();
    expect(screen.queryByText("Recently approved")).toBeNull();
    await user.click(screen.getByRole("button",{name:"Retry loading"}));
    expect(await screen.findByText("Recently approved")).toBeInTheDocument();
  });

  it("loads Home when a member is forbidden from viewing MCP connections", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) => {
      if (String(input).endsWith("/api/v1/mcp/connections")) {
        return Promise.resolve({
          ok: false,
          status: 403,
          statusText: "Forbidden",
          json: () => Promise.resolve({ detail: "Only an owner or admin can view MCP connections" }),
        } as Response);
      }
      return original(input, init);
    });
    render(<App />);

    expect(await screen.findByText("Recently approved")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Workspace unavailable" })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Search or jump to… ⌘K" }));
    const paletteResults = screen.getByRole("listbox", { name: "Results" });
    await user.click(within(paletteResults).getByRole("option", { name: /MCP setup/ }));
    expect(await screen.findByText("Only owners and admins can see MCP clients")).toBeInTheDocument();
    expect(screen.queryByText("No MCP clients yet")).not.toBeInTheDocument();
  });

  it("shows the empty MCP client state when an admin has no connected clients", async () => {
    const user = userEvent.setup();
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) =>
      String(input).endsWith("/api/v1/mcp/connections") ? mockJson([]) : original(input, init),
    );
    render(<App />);

    await screen.findByRole("heading", { name: "Recent activity" });
    await user.click(screen.getByRole("button", { name: "Search or jump to… ⌘K" }));
    const paletteResults = screen.getByRole("listbox", { name: "Results" });
    await user.click(within(paletteResults).getByRole("option", { name: /MCP setup/ }));
    expect(await screen.findByText("No MCP clients yet")).toBeInTheDocument();
    expect(screen.queryByText("Only owners and admins can see MCP clients")).not.toBeInTheDocument();
  });

  it("still reports a non-403 MCP connection failure while loading Home", async () => {
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) => {
      if (String(input).endsWith("/api/v1/mcp/connections")) {
        return Promise.reject(new Error("MCP connection request failed"));
      }
      return original(input, init);
    });
    render(<App />);

    expect(await screen.findByRole("heading", { name: "Workspace unavailable" })).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("MCP connection request failed");
  });

  it("keeps public home accessible when a token is already present", () => {
    window.history.replaceState(null,"","#/");render(<App/>);
    expect(screen.getByRole("heading", {name:/A shared brain for/})).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("keeps landing section links public and supports keyboard workflow tabs", async () => {
    window.history.replaceState(null,"","#/"); const user=userEvent.setup(); render(<App/>);
    await user.click(screen.getByRole("link", {name:/Inside the console/}));
    await waitFor(()=>expect(window.location.hash).toBe("#product"));
    expect(screen.getByRole("heading", {name:/A shared brain for/})).toBeInTheDocument();
    await user.click(screen.getByRole("tab", {name:/Capture/}));
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", {name:/Review/})).toHaveAttribute("aria-selected","true");
    expect(screen.getByRole("tabpanel", {name:/Capture|Review|Reuse/})).toHaveTextContent("awaiting approval");
    await user.keyboard("{End}");
    expect(screen.getByRole("tabpanel", {name:/Capture|Review|Reuse/})).toHaveTextContent("Approved knowledge");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("copies synthetic landing context and gives a usable failure message", async () => {
    window.history.replaceState(null,"","#/"); const user=userEvent.setup(); render(<App/>);
    const copy=vi.spyOn(navigator.clipboard,"writeText");
    await user.click(screen.getByRole("button", {name:"Copy sample context"}));
    expect(await screen.findByText("Sample context copied.")).toBeInTheDocument();
    expect(copy).toHaveBeenCalledWith(expect.stringContaining("Synthetic example"));
    copy.mockRejectedValueOnce(new Error("Copy denied"));
    await user.click(screen.getByRole("button", {name:"Copy sample context"}));
    expect(await screen.findByText(/Copy is unavailable here/)).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled(); copy.mockRestore();
  });

  it("switches public recall examples and exposes exact synthetic evidence without a workspace request", async () => {
    window.history.replaceState(null,"","#/"); const user=userEvent.setup(); render(<App/>);
    await user.click(screen.getByRole("tab", {name:"Context"}));
    await user.keyboard("{End}");
    expect(screen.getByRole("tab", {name:"History"})).toHaveAttribute("aria-selected","true");
    const history = screen.getByRole("tabpanel", {name:"History"});
    expect(history).toHaveTextContent("Send a written recap after every customer interview.");
    await user.click(within(history).getByText("Research practice · v2"));
    expect(history.querySelector("details")).toHaveAttribute("open");
    expect(history).toHaveTextContent("A written recap helps the whole team check what they heard before making a decision.");
    await user.keyboard("{Tab}");
    await user.click(screen.getByRole("tab", {name:"Evidence"}));
    expect(screen.getByRole("tabpanel",{name:"Evidence"})).toHaveTextContent("Record the rationale behind each product decision.");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("retains failed import content and retries a single capture", async () => {
    const originalFetch = vi.mocked(fetch).getMockImplementation()!;
    let captures = 0;
    vi.mocked(fetch).mockImplementation((input, init) => {
      if (String(input).endsWith("/sources") && init?.method === "POST") {
        captures++;
        return captures === 1 ? Promise.reject(new Error("Capture temporarily unavailable")) : mockJson(source);
      }
      return originalFetch(input, init);
    });
    window.history.replaceState(null, "", "#/console/import");
    const user = userEvent.setup(); render(<App/>);
    const title = await screen.findByLabelText("Title");
    await user.type(title, "Sample interview");
    const content = screen.getByLabelText("Source content");
    await user.type(content, "Retain the complete original interview and review its claims.");
    await user.click(screen.getByRole("button", {name:"Capture and extract"}));
    expect(await screen.findByRole("alert")).toHaveTextContent("Capture temporarily unavailable");
    expect(content).toHaveValue("Retain the complete original interview and review its claims.");
    await user.click(screen.getByRole("button", {name:"Capture and extract"}));
    expect(await screen.findByText("Source captured. Review its proposals in Inbox.")).toBeInTheDocument();
    expect(captures).toBe(2); expect(content).toHaveValue("");
  });

  it("previews and imports selected chat conversations with review-safe options", async () => {
    const originalFetch = vi.mocked(fetch).getMockImplementation()!;
    const preview = {
      provider: "chatgpt",
      total: 1,
      conversations: [{
        external_id: "chat-1",
        title: "Product research",
        created_at: "2025-02-14T00:00:00Z",
        user_turns: 3,
        assistant_turns: 3,
        chars: 420,
      }],
      unreadable: [{ external_id: "broken-1", title: "Unreadable chat", reason: "unreadable message branch" }],
    };
    const imported = {
      provider: "chatgpt",
      created: [{ source_id: "src_imported", title: "Product research", proposals: 2 }],
      skipped: [{ external_id: "broken-1", title: "Unreadable chat", reason: "unreadable" }],
    };
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/import/chats/preview")) return mockJson(preview);
      if (url.endsWith("/api/v1/import/chats")) return mockJson(imported);
      return originalFetch(input, init);
    });
    window.history.replaceState(null, "", "#/console/import");
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole("tab", { name: "ChatGPT / Claude" }));
    const file = new File(["synthetic export"], "chatgpt.json", { type: "application/json" });
    await user.upload(screen.getByLabelText("Choose a ChatGPT or Claude export"), file);

    expect(await screen.findByText("1 conversation couldn't be read and will be skipped.")).toBeInTheDocument();
    expect(screen.getByText("Product research")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Select none" }));
    expect(screen.getByRole("button", { name: "Import 0 conversations" })).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: "Select Product research" }));
    await user.click(screen.getByRole("checkbox", { name: "Include the assistant's replies" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "Visibility" }), "internal");
    await user.click(screen.getByRole("button", { name: "Import 1 conversation" }));

    expect(await screen.findByRole("button", { name: "Review 2 new proposals" })).toBeInTheDocument();
    expect(screen.getByText("unreadable")).toBeInTheDocument();
    const importCall = vi.mocked(fetch).mock.calls.find(([input]) =>
      String(input).endsWith("/api/v1/import/chats") && String(input) !== "mock",
    );
    expect(importCall).toBeDefined();
    const [, init] = importCall!;
    expect(init?.body).toBeInstanceOf(FormData);
    const body = init?.body as FormData;
    expect(body.get("file")).toBe(file);
    expect(body.get("conversation_ids")).toBe(JSON.stringify(["chat-1"]));
    expect(body.get("include_assistant")).toBe("true");
    expect(body.get("sensitivity")).toBe("internal");
    expect((init?.headers as Record<string, string>)["Content-Type"]).toBeUndefined();

    await user.click(screen.getByRole("button", { name: "Review 2 new proposals" }));
    await waitFor(() => expect(window.location.hash).toContain("/inbox"));
  });

  it("refuses to import more than 500 selected conversations in the browser", async () => {
    const originalFetch = vi.mocked(fetch).getMockImplementation()!;
    const conversations = Array.from({ length: 501 }, (_, index) => ({
      external_id: `chat-${index}`,
      title: `Conversation ${index}`,
      created_at: null,
      user_turns: 1,
      assistant_turns: 1,
      chars: 40,
    }));
    vi.mocked(fetch).mockImplementation((input, init) => {
      if (String(input).endsWith("/api/v1/import/chats/preview")) {
        return mockJson({ provider: "chatgpt", total: 501, conversations, unreadable: [] });
      }
      return originalFetch(input, init);
    });
    window.history.replaceState(null, "", "#/console/import");
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole("tab", { name: "ChatGPT / Claude" }));
    await user.upload(
      screen.getByLabelText("Choose a ChatGPT or Claude export"),
      new File(["synthetic export"], "large-chatgpt.json", { type: "application/json" }),
    );

    expect(await screen.findByText("Select 500 or fewer conversations before importing.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import 501 conversations" })).toBeDisabled();
    expect(
      vi.mocked(fetch).mock.calls.some(([input]) => String(input).endsWith("/api/v1/import/chats")),
    ).toBe(false);
  });

  it("requires a fresh empty-workspace preview and confirmation when the restore input changes", async () => {
    const original = vi.mocked(fetch).getMockImplementation()!;
    let empty = true;
    vi.mocked(fetch).mockImplementation((input, init) => {
      if (String(input).endsWith("/restore/preview")) {
        return mockJson({ schema_version: 4, valid: true, empty_workspace: empty, counts: {} });
      }
      return original(input, init);
    });
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Account and workspace" }));
    await user.click(screen.getByRole("button", { name: "Backup and restore workspace" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Backup & Restore" }));
    await user.click(dialog.getByRole("tab", { name: "Restore" }));
    await user.upload(dialog.getByLabelText("Select Backup File (.json or .oib)"), new File(["{}"], "sample.json", { type: "application/json" }));
    const preview = dialog.getByRole("button", { name: "Preview Restore" });
    await waitFor(() => expect(preview).toBeEnabled());
    await user.click(preview);
    await user.click(await dialog.findByRole("checkbox"));
    expect(dialog.getByRole("button", { name: "Restore Workspace" })).toBeEnabled();
    await user.type(dialog.getByLabelText(/Decryption Passphrase/), "test");
    expect(dialog.queryByRole("button", { name: "Restore Workspace" })).toBeNull();
    empty = false;
    await user.click(dialog.getByRole("button", { name: "Preview Restore" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("empty workspace");
    expect(dialog.queryByRole("checkbox")).toBeNull();
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).endsWith("/restore"))).toBe(false);
  });

  it("blocks malformed backups and requires a new preview after a failed restore", async () => {
    const original = vi.mocked(fetch).getMockImplementation()!;
    let valid = false;
    vi.mocked(fetch).mockImplementation((input, init) => {
      if (String(input).endsWith("/restore/preview")) {
        return mockJson({ schema_version: 4, valid, empty_workspace: true, blockers: valid ? [] : ["Invalid backup"] });
      }
      if (String(input).endsWith("/restore")) return Promise.reject(new Error("Restore unavailable"));
      return original(input, init);
    });
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Account and workspace" }));
    await user.click(screen.getByRole("button", { name: "Backup and restore workspace" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Backup & Restore" }));
    await user.click(dialog.getByRole("tab", { name: "Restore" }));
    const file = dialog.getByLabelText("Select Backup File (.json or .oib)");
    const preview = dialog.getByRole("button", { name: "Preview Restore" });
    await user.upload(file, new File(["{"], "broken.json"));
    await waitFor(() => expect(preview).toBeEnabled());
    await user.click(preview);
    expect(await dialog.findByRole("alert")).toHaveTextContent("Invalid backup");
    expect(dialog.queryByRole("checkbox")).toBeNull();
    valid = true;
    await user.upload(file, new File(["{}"], "valid.json"));
    await waitFor(() => expect(preview).toBeEnabled());
    await user.click(preview);
    await user.click(await dialog.findByRole("checkbox"));
    await user.click(dialog.getByRole("button", { name: "Restore Workspace" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("Restore unavailable");
    expect(dialog.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByText("Workspace restored from backup.")).toBeNull();
  });

  it("previews a transfer, posts passphrases in JSON, and gates transfer on the exact source id", async () => {
    const originalFetch = vi.mocked(fetch).getMockImplementation()!;
    const transferPreview = {
      schema_version: 4,
      valid: true,
      empty_workspace: true,
      counts: { sources: 1, proposals: 2, knowledge: 1 },
      blockers: [],
      source_workspace_id: "source-workspace-01",
      dropped: ["api_keys", "grants", "members"],
      remapped_ids: 0,
    };
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/transfer/preview")) return mockJson(transferPreview);
      if (url.endsWith("/api/v1/transfer")) return mockJson({ ...transferPreview, remapped_ids: 4 });
      return originalFetch(input, init);
    });
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Account and workspace" }));
    await user.click(screen.getByRole("button", { name: "Backup and restore workspace" }));
    const dialog = await screen.findByRole("dialog", { name: "Backup & Restore" });
    await user.click(within(dialog).getByRole("tab", { name: "Move a Brain here" }));
    await user.upload(
      within(dialog).getByLabelText("Select Backup File (.oib or .json)"),
      new File([JSON.stringify({ workspace: { id: "source-workspace-01" } })], "brain.oib", {
        type: "application/json",
      }),
    );
    const passphrase = "ownership-🔑-café";
    await user.type(within(dialog).getByLabelText("Passphrase (if the backup is encrypted)"), passphrase);
    const previewButton = within(dialog).getByRole("button", { name: "Preview transfer" });
    await waitFor(() => expect(previewButton).toBeEnabled());
    await user.click(previewButton);

    expect(await within(dialog).findByText("api_keys")).toBeInTheDocument();
    expect(within(dialog).getByText("grants")).toBeInTheDocument();
    const previewCall = vi.mocked(fetch).mock.calls.find(([input]) =>
      String(input).endsWith("/api/v1/transfer/preview"),
    );
    expect(previewCall).toBeDefined();
    const [previewUrl, previewInit] = previewCall!;
    expect(String(previewUrl)).not.toContain(passphrase);
    expect(JSON.parse(String(previewInit?.body))).toEqual({
      backup: { workspace: { id: "source-workspace-01" } },
      passphrase,
    });

    const moveButton = within(dialog).getByRole("button", { name: "Move a Brain here" });
    expect(moveButton).toBeDisabled();
    const confirmation = within(dialog).getByLabelText("Type the source workspace ID to confirm");
    await user.type(confirmation, "source-workspace-01x");
    expect(moveButton).toBeDisabled();
    await user.clear(confirmation);
    await user.type(confirmation, "source-workspace-01");
    expect(moveButton).toBeEnabled();
    await user.click(moveButton);

    expect(await within(dialog).findByText("Transfer complete")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Passphrase (if the backup is encrypted)")).toHaveValue("");
    const transferCall = vi.mocked(fetch).mock.calls.find(([input]) =>
      String(input).endsWith("/api/v1/transfer"),
    );
    expect(transferCall).toBeDefined();
    const [transferUrl, transferInit] = transferCall!;
    expect(String(transferUrl)).not.toContain(passphrase);
    expect(JSON.parse(String(transferInit?.body))).toEqual({
      backup: { workspace: { id: "source-workspace-01" } },
      passphrase,
      confirm_empty_workspace: true,
      confirm_source_workspace: "source-workspace-01",
    });
  });

  it("shows the server's owner/admin denial when a member previews a transfer", async () => {
    const originalFetch = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) => {
      if (String(input).endsWith("/api/v1/transfer/preview")) {
        return Promise.resolve({
          ok: false,
          status: 403,
          statusText: "Forbidden",
          json: () => Promise.resolve({ detail: "Workspace owner or admin access is required." }),
        } as Response);
      }
      return originalFetch(input, init);
    });
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Account and workspace" }));
    await user.click(screen.getByRole("button", { name: "Backup and restore workspace" }));
    const dialog = await screen.findByRole("dialog", { name: "Backup & Restore" });
    await user.click(within(dialog).getByRole("tab", { name: "Move a Brain here" }));
    await user.upload(
      within(dialog).getByLabelText("Select Backup File (.oib or .json)"),
      new File([JSON.stringify({ workspace: { id: "source-workspace" } })], "brain.json", {
        type: "application/json",
      }),
    );
    const previewButton = within(dialog).getByRole("button", { name: "Preview transfer" });
    await waitFor(() => expect(previewButton).toBeEnabled());
    await user.click(previewButton);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Workspace owner or admin access is required.",
    );
  });

  it("leaves preview pages out of the live console but keeps them in the demo", async () => {
    window.history.replaceState(null, "", "#/console/overview");
    const user = userEvent.setup();
    const { unmount } = render(<App/>);
    const liveNavigation = screen.getByRole("navigation", { name: "Primary navigation" });
    await user.click(within(liveNavigation).getByRole("button", { name: "More" }));
    await screen.findByRole("button", { name: "Working Memory" });
    expect(screen.getByRole("button", { name: "Agent runs" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Settings Preview" })).toBeNull();
    unmount();
    window.history.replaceState(null, "", "#/demo/overview");
    render(<App/>);
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(await screen.findByRole("button", { name: "Settings Preview" })).toBeInTheDocument();
  });

  it.each(["owner", "admin"])(
    "makes live Governance settings reachable to %s",
    async (role) => {
      window.history.replaceState(null, "", "#/console/overview");
      mockSignedInSession(
        () => Promise.resolve({ ok: true, status: 204 } as Response),
        role,
        "ws_default",
      );
      const user = userEvent.setup();
      render(<App />);
      const primary = screen.getByRole("navigation", { name: "Primary navigation" });
      await user.click(within(primary).getByRole("button", { name: "More" }));
      const settings = await screen.findByRole("button", { name: "Settings" });
      await user.click(settings);
      const settingsNavigation = screen.getByRole("navigation", {
        name: "Settings navigation",
      });
      await user.click(within(settingsNavigation).getByRole("button", { name: "Governance" }));
      expect(
        await screen.findByRole("heading", { name: "Auto-Approval Policy Governance" }),
      ).toBeInTheDocument();
    },
  );

  it("assigns a demo research goal, verifies its evidence and tracks the result locally", async () => {
    window.history.replaceState(null, "", "#/demo/ask");
    const user = userEvent.setup();
    render(<App/>);
    const input = await screen.findByLabelText("Question");
    fireEvent.change(input, { target: { value: "Who owns the first customer week?" } });
    await user.click(screen.getByRole("button", { name: "Assign a goal" }));
    await user.click(screen.getByRole("button", { name: "Assign research" }));
    const drawer = await screen.findByRole("dialog", { name: "Run details" });
    expect(await within(drawer).findByText("Assign one named owner for the first customer week.")).toBeVisible();
    await user.click(await within(drawer).findByRole("button", { name: "Verify result" }));
    expect(await within(drawer).findByText(/Verified by/)).toBeVisible();
    await user.click(within(drawer).getByRole("button", { name: "Close details" }));
    expect(await screen.findByRole("button", { name: "Verified 1" })).toBeVisible();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("queues a workspace goal with its due date and stops the pending run", async () => {
    window.history.replaceState(null, "", "#/console/ask");
    const original = vi.mocked(fetch).getMockImplementation()!;
    const goal = "What is the refund window?";
    let stopped = false;
    vi.mocked(fetch).mockImplementation((url, init) => {
      if (String(url).endsWith("/api/v1/work-items") && init?.method === "POST") {
        return mockJson({ turn_id: "trn_1" });
      }
      if (String(url).endsWith("/api/v1/turns/trn_1/stop") && init?.method === "POST") {
        stopped = true;
        return mockJson({});
      }
      if (String(url).endsWith("/api/v1/operations/trn_1")) {
        return mockJson({
          goal, owner: "Workspace owner", due_date: "2027-01-31", bucket: stopped ? "history" : "in_progress",
          turn: { id: "trn_1", status: stopped ? "cancelled" : "pending", steps_used: 0,
            step_budget: 2, steps: [], plan: ["search_knowledge"], stop_reason: stopped ? "stopped_by_user" : "" },
        });
      }
      return original(url, init);
    });
    const user = userEvent.setup();
    render(<App/>);
    fireEvent.change(await screen.findByLabelText("Question"), { target: { value: goal } });
    await user.click(screen.getByRole("button", { name: "Assign a goal" }));
    fireEvent.change(screen.getByLabelText(/Due date/), { target: { value: "2027-01-31" } });
    await user.click(screen.getByRole("button", { name: "Assign research" }));
    const drawer = await screen.findByRole("dialog", { name: "Run details" });
    expect(await within(drawer).findByText(goal)).toBeVisible();
    const request = vi.mocked(fetch).mock.calls.find(([url]) => String(url).endsWith("/api/v1/work-items"));
    expect(JSON.parse(String(request?.[1]?.body))).toEqual({
      goal, due_date: "2027-01-31", request_id: expect.any(String),
    });
    await user.click(await within(drawer).findByRole("button", { name: "Stop run" }));
    expect(await within(drawer).findByText("Ended · stopped by user")).toBeVisible();
    expect(within(drawer).queryByRole("button", { name: "Stop run" })).toBeNull();
  });

  it("shows a blocked demo assignment without a verification action", async () => {
    window.history.replaceState(null, "", "#/demo/ask");
    const user = userEvent.setup();
    render(<App/>);
    fireEvent.change(await screen.findByLabelText("Question"), { target: { value: "Unmatchedxyz?" } });
    await user.click(screen.getByRole("button", { name: "Assign a goal" }));
    await user.click(screen.getByRole("button", { name: "Assign research" }));
    const drawer = await screen.findByRole("dialog", { name: "Run details" });
    expect(await within(drawer).findByText("Blocked")).toBeVisible();
    expect(within(drawer).queryByRole("button", { name: "Verify result" })).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each(["select", "paste", "paste and trim"])("preserves the workspace policy when changing mode via %s", async method => {
    window.history.replaceState(null, "", "#/console/proactivity");
    const original = vi.mocked(fetch).getMockImplementation()!;
    const policy = { channel: "#sales", mode: "mentions", min_confidence: 0.4,
      answer_threshold: 0.9, allow_investigate: false, react: true };
    const updated_at = "2026-12-19T14:00:00.123456Z";
    vi.mocked(fetch).mockImplementation((url, init) => {
      if (!String(url).endsWith("/proactivity")) return original(url, init);
      if (init?.method === "PUT") return mockJson(JSON.parse(String(init.body)));
      return mockJson([{ ...policy, updated_at }]);
    });
    const user = userEvent.setup();
    render(<App/>);
    const channel = await screen.findByLabelText("Channel");
    if (method !== "select") {
      await user.click(channel);
      await user.paste("  #sales ");
      expect(screen.getByLabelText("Allow investigation")).not.toBeChecked();
    } else {
      await user.click(screen.getByRole("button", { name: /#sales/ }));
    }
    await user.selectOptions(screen.getByLabelText("Mode"), "off");
    if (method === "paste and trim") fireEvent.change(channel, { target: { value: "#sales" } });
    await user.click(screen.getByRole("button", { name: "Save policy" }));
    expect(await screen.findByText("Saved policy for #sales")).toBeVisible();
    const request = vi.mocked(fetch).mock.calls.find(([, init]) => init?.method === "PUT");
    expect(JSON.parse(String(request?.[1]?.body))).toEqual({
      ...policy, mode: "off", expected_updated_at: updated_at,
    });
  });

  it("reloads the latest channel policy after a conflicting save", async () => {
    window.history.replaceState(null, "", "#/console/proactivity");
    const original = vi.mocked(fetch).getMockImplementation()!;
    const saved = { channel: "#sales", mode: "mentions", min_confidence: 0.4,
      answer_threshold: 0.9, allow_investigate: false, react: true, updated_at: "2026-12-19T14:05:00Z" };
    let created = false;
    vi.mocked(fetch).mockImplementation((url, init) => {
      if (!String(url).endsWith("/proactivity")) return original(url, init);
      if (init?.method !== "PUT") return mockJson(created ? [saved] : []);
      const body = JSON.parse(String(init.body));
      if (!created) {
        expect(body.expected_updated_at).toBe("new");
        created = true;
        return Promise.resolve(new Response(JSON.stringify({ detail: "This policy changed." }), { status: 409 }));
      }
      expect(body).toMatchObject({
        expected_updated_at: saved.updated_at, mode: "off", answer_threshold: 0.9, allow_investigate: false,
      });
      return mockJson({ ...saved, mode: "off" });
    });
    const user = userEvent.setup();
    render(<App/>);
    await user.type(await screen.findByLabelText("Channel"), "#sales");
    await user.click(screen.getByRole("button", { name: "Save policy" }));
    await user.click(await screen.findByRole("button", { name: "Reload policy" }));
    expect(await screen.findByRole("button", { name: /#sales/ })).toBeVisible();
    expect(screen.getByLabelText("Allow investigation")).not.toBeChecked();
    await user.selectOptions(screen.getByLabelText("Mode"), "off");
    await user.click(screen.getByRole("button", { name: "Save policy" }));
    expect(await screen.findByText("Saved policy for #sales")).toBeVisible();
  });

  it("creates a webhook and shows its secret only in the creation state", async () => {
    window.history.replaceState(null, "", "#/console/proactivity");
    const original = vi.mocked(fetch).getMockImplementation()!;
    const safeWebhook = {
      id: "whk_test", name: "Release updates", channel: "webhook:releases",
      format: "github", status: "active", last_event_at: null, created_at: "2026-12-20T00:00:00Z",
    };
    let saved = false;
    vi.mocked(fetch).mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/webhooks") && init?.method === "POST") {
        saved = true;
        return mockJson({
          ...safeWebhook,
          url: "https://brain.example/api/v1/triggers/webhooks/whk_test",
          secret: "one-time-secret",
        });
      }
      if (url.endsWith("/api/v1/webhooks")) return mockJson(saved ? [safeWebhook] : []);
      if (url.endsWith("/api/v1/proactivity")) return mockJson([]);
      return original(input, init);
    });
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText("No webhooks configured.");
    await user.type(await screen.findByLabelText("Webhook name"), "Release updates");
    await user.type(screen.getByLabelText("Channel suffix"), "releases");
    await user.selectOptions(screen.getByLabelText("Format"), "github");
    await user.click(screen.getByRole("button", { name: "Create webhook" }));

    expect(await screen.findByText("one-time-secret")).toBeVisible();
    expect(screen.getByText("You won’t see this secret again.")).toBeVisible();
    expect(screen.getByText("webhook:releases · github · active")).toBeVisible();
    const request = vi.mocked(fetch).mock.calls.find(([url, init]) =>
      String(url).endsWith("/api/v1/webhooks") && init?.method === "POST",
    );
    expect(JSON.parse(String(request?.[1]?.body))).toEqual({
      name: "Release updates", channel: "webhook:releases", format: "github",
    });
    const copy = vi.spyOn(navigator.clipboard, "writeText");
    await user.click(screen.getByRole("button", { name: "Copy secret" }));
    await waitFor(() => expect(copy).toHaveBeenCalledWith("one-time-secret"));
    copy.mockRestore();
  });

  it("opens a source deep link and reports an unavailable record", async () => {
    window.history.replaceState(null, "", "#/demo/sources?record=missing-record");
    render(<App/>);
    expect(await screen.findByRole("heading", {name:"Source unavailable"})).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("keeps key previews away from the real API", async () => {
    window.history.replaceState(null, "", "#/demo/api-keys");
    const user = userEvent.setup(); render(<App/>);
    await user.click(await screen.findByRole("button", {name:"Create key · Preview"}));
    await user.type(screen.getByLabelText("Name"), "Dummy development row");
    await user.click(screen.getByRole("button", {name:"Add preview row"}));
    await user.click(screen.getByRole("button", {name:/Dummy development row/}));
    await user.click(screen.getByRole("button", {name:"Remove preview row"}));
    expect(screen.getByText("No preview keys yet")).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("contains mobile More navigation focus and restores it on Escape", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    window.history.replaceState(null, "", "#/demo/brain");
    const user = userEvent.setup(); render(<App/>);
    const opener = await screen.findByRole("button", {name:"More"});
    expect(screen.queryByRole("dialog", {name:"Workspace navigation"})).toBeNull();
    await user.click(opener);
    const close = screen.getByRole("button", {name:"Close navigation"});
    expect(close).toHaveFocus();
    await user.keyboard("{Shift>}{Tab}{/Shift}");
    expect(screen.getByRole("button", {name:/Switch to (light|dark) theme/})).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(opener).toHaveFocus();
    expect(opener).toHaveAttribute("aria-expanded", "false");
  });

  it("opens mobile search and restores focus after cancelling the palette", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    window.history.replaceState(null, "", "#/demo/brain");
    const user = userEvent.setup(); render(<App/>);
    const searchButton = await screen.findByRole("button", {name:"Open search"});
    await user.click(searchButton);
    const search = screen.getByRole("dialog", {name:"Search and jump to"});
    const input = within(search).getByRole("textbox");
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(input).toHaveAttribute("aria-activedescendant", within(search).getAllByRole("option").at(-1)!.id);
    fireEvent(search, new Event("cancel", {bubbles:true, cancelable:true}));
    expect(searchButton).toHaveFocus();
    expect(screen.queryByRole("dialog", {name:"Search and jump to"})).toBeNull();
  });

  it("offers the first-owner claim to a signed-in stranger with no membership", async () => {
    // A human session (not a machine token) that is not yet a member of any
    // workspace: a sign-in proves who, not reach, so the explicit claim step
    // shows rather than an empty workspace that would 403.
    window.sessionStorage.setItem(SESSION_KEY, "test-session");
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/auth/me"))
        return mockJson({ user: { id: "u1", provider: "google", email: "a@example.com", display_name: "A" }, memberships: [] });
      return mockJson({});
    });
    render(<App />);
    expect(await screen.findByRole("heading", { name: /Claim this Brain/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Claim this Brain/i })).toBeInTheDocument();
  });

  it("offers a top-level Google sign-in button on the gate", async () => {
    // clearToken() (not sessionStorage.clear()): the module keeps an in-memory
    // credential fallback for private mode, and a bare storage wipe leaves that
    // fallback holding an earlier test's token.
    clearToken();
    window.history.replaceState(null, "", "#/login");
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/auth/status")) return mockJson({ sign_in_available: true, provider: "google" });
      return mockJson({});
    });
    render(<App />);
    expect(await screen.findByRole("button", { name: /Sign in with Google/i })).toBeInTheDocument();
    // Regression guard: the gate must not mint the sign-in state/nonce at
    // render time. If it does, painting the gate on the return from Google
    // overwrites the in-flight pair before the exchange runs and every return
    // fails its own round-trip check. The pair is minted at click time only.
    expect(window.sessionStorage.getItem("brain.google.state")).toBeNull();
    // A pasted Google ID token cannot carry the server-issued nonce, so the
    // Google sign-in tab offers the redirect only.
    expect(screen.queryByLabelText("Sign-in credential")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Sign in$/ })).not.toBeInTheDocument();
  });

  it("uses the saved console theme on the login gate and lets it be changed there", async () => {
    const previousTheme = window.localStorage.getItem("brain.theme");
    clearToken();
    window.localStorage.setItem("brain.theme", "light");
    window.history.replaceState(null, "", "#/login");
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      if (String(input).includes("/auth/status")) return mockJson({ sign_in_available: true, provider: "google" });
      return mockJson({});
    });

    try {
      const user = userEvent.setup();
      render(<App />);
      await waitFor(() => {
        expect(document.documentElement.dataset.surface).toBe("console");
        expect(document.documentElement.dataset.theme).toBe("light");
      });
      await user.click(await screen.findByRole("button", { name: "Switch to dark theme" }));
      await waitFor(() => {
        expect(document.documentElement.dataset.theme).toBe("dark");
        expect(window.localStorage.getItem("brain.theme")).toBe("dark");
      });
      expect(screen.getByRole("button", { name: "Switch to light theme" })).toBeInTheDocument();
    } finally {
      if (previousTheme === null) window.localStorage.removeItem("brain.theme");
      else window.localStorage.setItem("brain.theme", previousTheme);
    }
  });

  it("exchanges a Google redirect return for a session and offers the claim step", async () => {
    // Returning from accounts.google.com: the ID token rides in the URL fragment
    // and is exchanged once for a session (regression test: the embedded Google
    // button is unreliable in some browsers, so this redirect path is the one
    // that must never break). No token is held — that is the state a returning
    // signer-in is in.
    clearToken();
    window.sessionStorage.setItem("brain.google.state", JSON.stringify({ state: "s1", nonce: "n1" }));
    // Google's real fragment echoes `state` but NOT `nonce` (the nonce rides in
    // the ID token's claims) — mirror that exactly.
    window.history.replaceState(null, "", "#id_token=fake-google-id-token&state=s1");
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/auth/login"))
        return mockJson({ session_token: "sess-abc", expires_at: new Date().toISOString(), user: { id: "u1", provider: "google", email: "a@example.com", display_name: "A" } });
      if (url.includes("/auth/me"))
        return mockJson({ user: { id: "u1", provider: "google", email: "a@example.com", display_name: "A" }, memberships: [] });
      return mockJson({});
    });
    render(<App />);
    expect(await screen.findByRole("heading", { name: /Claim this Brain/i })).toBeInTheDocument();
    const loginCall = vi.mocked(fetch).mock.calls.find((c) => String(c[0]).includes("/auth/login"));
    expect(loginCall).toBeDefined();
    expect(JSON.parse(String(loginCall![1]!.body))).toEqual({ credential: "fake-google-id-token", nonce: "n1" });
    // the ID-token fragment must not linger (the app replaces it with its own
    // console route as it unlocks)
    expect(window.location.hash).not.toContain("id_token");
  });

  it("never exchanges a Google return when this tab holds no sign-in nonce", async () => {
    clearToken();
    window.sessionStorage.setItem("brain.google.state", JSON.stringify({ state: "s1" }));
    window.history.replaceState(null, "", "#id_token=fake-google-id-token&state=s1");
    vi.mocked(fetch).mockImplementation(() => mockJson({}));
    render(<App />);
    await waitFor(() => expect(window.sessionStorage.getItem("brain.google.state")).toBeNull());
    expect(vi.mocked(fetch).mock.calls.some((c) => String(c[0]).includes("/auth/login"))).toBe(false);
  });

  it("never exchanges a Google return whose state does not match this tab's sign-in", async () => {
    // The state round-trip is the CSRF binding: a response that does not carry
    // this tab's state must be burned before any credential reaches the API.
    clearToken();
    window.sessionStorage.setItem("brain.google.state", JSON.stringify({ state: "s1", nonce: "n1" }));
    window.history.replaceState(null, "", "#id_token=fake-google-id-token&state=ATTACKER-STATE");
    vi.mocked(fetch).mockImplementation(() => mockJson({}));
    render(<App />);
    await waitFor(() => expect(window.sessionStorage.getItem("brain.google.state")).toBeNull());
    expect(vi.mocked(fetch).mock.calls.some((c) => String(c[0]).includes("/auth/login"))).toBe(false);
  });

});
