import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { BrainClient } from "../dist/index.js";

describe("@openbrain/sdk BrainClient", () => {
  it("initializes with default options and formats base URL", () => {
    const client = new BrainClient({ baseUrl: "http://example.com:8000/" });
    assert.ok(client);
  });

  it("sends appropriate headers including token and user agent", async () => {
    let capturedUrl = "";
    let capturedOptions = {};

    const mockFetch = async (url, options) => {
      capturedUrl = String(url);
      capturedOptions = options;
      return {
        ok: true,
        status: 200,
        json: async () => ({ id: "src_1", title: "Test", kind: "note" }),
      };
    };

    const client = new BrainClient({
      baseUrl: "http://localhost:8000",
      apiKey: "test-token-123",
      fetch: mockFetch,
    });

    const result = await client.add({ content: "Hello memory world" });
    assert.equal(result.id, "src_1");
    assert.equal(capturedUrl, "http://localhost:8000/api/v1/sources");
    assert.equal(capturedOptions.method, "POST");
    assert.equal(capturedOptions.headers["X-Brain-Token"], "test-token-123");
    assert.equal(capturedOptions.headers["User-Agent"], "@openbrain/sdk/2.0.0");
    assert.equal(capturedOptions.headers["Content-Type"], "application/json");

    const body = JSON.parse(capturedOptions.body);
    assert.equal(body.content, "Hello memory world");
    assert.equal(body.title, "Hello memory world");
    assert.equal(body.kind, "note");
  });

  it("sends a human session instead of a token and rejects both", async () => {
    let capturedOptions = {};
    const client = new BrainClient({
      session: "human-session",
      fetch: async (_url, options) => {
        capturedOptions = options;
        return {
          ok: true,
          status: 200,
          json: async () => ({ id: "src_1" }),
        };
      },
    });

    await client.add({ content: "Session-authenticated request" });
    assert.equal(capturedOptions.headers["X-Brain-Session"], "human-session");
    assert.equal("X-Brain-Token" in capturedOptions.headers, false);
    assert.throws(
      () => new BrainClient({ apiKey: "agent-token", session: "human-session" }),
      /mutually exclusive/,
    );
  });

  it("handles search queries with bi-temporal as_of and known_at parameters", async () => {
    let capturedUrl = "";

    const mockFetch = async (url) => {
      capturedUrl = String(url);
      return {
        ok: true,
        status: 200,
        json: async () => [
          {
            id: "k_1",
            statement: "Postgres 16 is standard",
            valid_from: "2024-01-01T00:00:00Z",
          },
        ],
      };
    };

    const client = new BrainClient({ baseUrl: "http://localhost:8000", fetch: mockFetch });

    const pastDate = new Date("2024-06-01T12:00:00Z");
    const results = await client.search({
      query: "postgres",
      as_of: pastDate,
      known_at: new Date("2024-06-03T12:00:00Z"),
      include_superseded: true,
    });

    assert.equal(results.length, 1);
    assert.ok(capturedUrl.includes("/api/v1/knowledge?"));
    assert.ok(capturedUrl.includes("q=postgres"));
    assert.ok(capturedUrl.includes("as_of=2024-06-01T12%3A00%3A00.000Z") || capturedUrl.includes("as_of=2024-06-01"));
    assert.ok(capturedUrl.includes("include_superseded=true"));
    assert.equal(new URL(capturedUrl).searchParams.get("known_at"), "2024-06-03T12:00:00.000Z");
  });

  it("reads scoped overview counts and propagates API errors", async () => {
    const overview = {
      sources: 1, proposals: 2, canonical: 1, pending_reviews: 1, active_canonical: 0,
      proposals_by_status: { proposed: 1, approved: 1, rejected: 0 },
      recent_activity: [],
      engine: { name: "local", available: true, detail: "", container_tag: "", degraded: false },
    };
    const calls = [];
    const client = new BrainClient({
      baseUrl: "https://brain.example",
      fetch: async (url, options) => {
        calls.push([options.method, new URL(url).pathname]);
        return calls.length === 1
          ? { ok: true, status: 200, json: async () => overview }
          : { ok: false, status: 403, text: async () => "Forbidden" };
      },
    });
    assert.deepEqual(await client.overview(), overview);
    await assert.rejects(client.overview(), /\(403\): Forbidden/);
    assert.deepEqual(calls, [["GET", "/api/v1/overview"], ["GET", "/api/v1/overview"]]);
  });

  it("reads workspace and job timelines with the live filters", async () => {
    const event = { id: "ep_1", job_id: "job_1", event_type: "source", summary: "Rollout notes" };
    const calls = [];
    const client = new BrainClient({
      baseUrl: "https://brain.example",
      fetch: async (url, options) => {
        const { pathname, searchParams } = new URL(url);
        calls.push([options.method, pathname, Object.fromEntries(searchParams), options.body]);
        return { ok: true, status: 200, json: async () => calls.length === 1 ? [] : [event] };
      },
    });
    assert.deepEqual(await client.timeline(), []);
    assert.deepEqual(await client.timeline({
      job_id: "job_1/x",
      event_type: "source",
      clock: "recorded_at",
      since: new Date("2026-01-01T00:00:00Z"),
      until: "2026-02-01T00:00:00Z",
      limit: 4,
    }), [event]);
    assert.deepEqual(calls, [
      ["GET", "/api/v1/timeline", {}, undefined],
      ["GET", "/api/v1/jobs/job_1%2Fx/timeline", {
        event_type: "source", clock: "recorded_at", since: "2026-01-01T00:00:00.000Z",
        until: "2026-02-01T00:00:00Z", limit: "4",
      }, undefined],
    ]);
  });

  it("captures job sources and transcripts and handles an empty redaction response", async () => {
    const calls = [];
    const captured = { source_id: "src_1" };
    const client = new BrainClient({
      baseUrl: "https://brain.example",
      fetch: async (url, options) => {
        const path = new URL(url).pathname;
        calls.push([options.method, path, options.body && JSON.parse(options.body)]);
        return path.endsWith("/redact")
          ? { ok: true, status: 204 }
          : { ok: true, status: 201, json: async () => captured };
      },
    });
    const source = { title: "Rollout notes", content: "Notes from the rollout meeting" };
    assert.deepEqual(await client.captureJobSource("job_1/x", source), captured);
    assert.deepEqual(await client.captureJobTranscript("job_1/x", {
      ...source, retention_days: 7, occurred_at: new Date("2026-01-01T00:00:00Z"),
    }), captured);
    assert.equal(await client.redactSource("src_1/x"), undefined);
    assert.deepEqual(calls, [
      ["POST", "/api/v1/jobs/job_1%2Fx/sources", source],
      ["POST", "/api/v1/jobs/job_1%2Fx/transcripts", {
        ...source, retention_days: 7, occurred_at: "2026-01-01T00:00:00.000Z",
      }],
      ["POST", "/api/v1/sources/src_1%2Fx/redact", undefined],
    ]);
  });

  it("surfaces API errors from timeline, capture, and redaction requests", async () => {
    const source = { title: "Rollout notes", content: "Notes from the rollout meeting" };
    const client = new BrainClient({
      baseUrl: "https://brain.example",
      fetch: async (url) => {
        const path = new URL(url).pathname;
        const [status, detail] = path.endsWith("/redact") ? [403, "Admin role required"]
          : path.endsWith("/transcripts") ? [409, "Capture disabled"] : [404, "Job not found"];
        return { ok: false, status, text: async () => detail };
      },
    });
    await assert.rejects(client.timeline({ job_id: "missing" }), /\(404\): Job not found/);
    await assert.rejects(client.captureJobSource("missing", source), /\(404\): Job not found/);
    await assert.rejects(client.captureJobTranscript("job_1", source), /\(409\): Capture disabled/);
    await assert.rejects(client.redactSource("src_1"), /\(403\): Admin role required/);
  });

  it("handles ask query for grounded QA", async () => {
    let capturedBody = "";

    const mockFetch = async (url, options) => {
      capturedBody = options.body;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          answer: "PostgreSQL 16 is the standard database.",
          citations: [
            {
              knowledge_id: "k_1",
              source_id: "s_1",
              source_title: "Tech Stack",
              excerpt: "We use Postgres 16",
            },
          ],
          grounded: true,
        }),
      };
    };

    const client = new BrainClient({ baseUrl: "http://localhost:8000", fetch: mockFetch });
    const res = await client.ask("What is our database?");

    assert.equal(res.grounded, true);
    assert.equal(res.citations.length, 1);
    const parsed = JSON.parse(capturedBody);
    assert.equal(parsed.question, "What is our database?");
  });

  it("handles batch approval and rejection", async () => {
    const mockFetch = async (url, options) => {
      const parsed = JSON.parse(options.body);
      if (url.includes("/batch-approve")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            approved_count: parsed.proposal_ids.length,
            knowledge_ids: ["k_10", "k_11"],
            failed_ids: [],
          }),
        };
      }
      if (url.includes("/batch-reject")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            declined_count: parsed.proposal_ids.length,
            declined_ids: parsed.proposal_ids,
          }),
        };
      }
      return { ok: false, status: 404, text: async () => "Not found" };
    };

    const client = new BrainClient({ baseUrl: "http://localhost:8000", fetch: mockFetch });

    const approveRes = await client.batchApprove(["p_1", "p_2"]);
    assert.equal(approveRes.approved_count, 2);
    assert.deepEqual(approveRes.knowledge_ids, ["k_10", "k_11"]);

    const rejectRes = await client.batchReject(["p_3", "p_4"], "Outdated claims");
    assert.equal(rejectRes.declined_count, 2);
  });

  it("throws descriptive error on API failures", async () => {
    const mockFetch = async () => ({
      ok: false,
      status: 403,
      text: async () => "Unauthorized: Invalid token",
    });

    const client = new BrainClient({ baseUrl: "http://localhost:8000", fetch: mockFetch });

    await assert.rejects(
      async () => {
        await client.proposals();
      },
      /OpenBrain API error \(403\): Unauthorized: Invalid token/
    );
  });

  it("creates, lists, inspects, resumes, and checkpoints shared-context jobs", async () => {
    const job = { id: "job_1", title: "Rollout", goal: "Ship the rollout", version: 1 };
    const detail = { job, latest_checkpoint: null, artifacts: [] };
    const resumed = {
      ...detail, brief: "Goal: Ship the rollout", canonical_knowledge: [],
      owner_profile: null, unreviewed_drafts: [],
    };
    const checkpointed = {
      ...detail, job: { ...job, version: 2 }, latest_checkpoint: { summary: "Reviewed" },
    };
    const calls = [];
    const responses = [job, [], detail, resumed, checkpointed];
    const client = new BrainClient({
      workspaceId: "work",
      apiKey: "test-key",
      fetch: async (url, options) => {
        const parsed = new URL(url);
        const body = options.body === undefined ? undefined : JSON.parse(options.body);
        calls.push([options.method, parsed.pathname + parsed.search, body]);
        assert.equal(options.headers["X-Brain-Workspace"], "work");
        assert.equal(options.headers["X-Brain-Token"], "test-key");
        return { ok: true, status: 200, json: async () => responses.shift() };
      },
    });
    const create = { title: "Rollout", goal: "Ship the rollout", client: "claude-code" };
    const checkpoint = {
      expected_version: 1,
      summary: "Reviewed",
      client: "codex",
      next_steps: ["Confirm rollout"],
      unreviewed_drafts: ["Draft"],
      metadata: { stage: [1, true] },
      artifacts: [{ kind: "link", title: "Checklist", uri: "https://example.test" }],
    };
    assert.deepEqual(await client.createJob(create), job);
    assert.deepEqual(await client.listJobs(7), []);
    assert.deepEqual(await client.inspectJob("job_1?test"), detail);
    assert.deepEqual(await client.resumeJob(job.id, { limit: 4, max_chars: 800 }), resumed);
    assert.deepEqual(await client.checkpointJob(job.id, checkpoint), checkpointed);
    assert.deepEqual(calls, [
      ["POST", "/api/v1/jobs", create],
      ["GET", "/api/v1/jobs?limit=7", undefined],
      ["GET", "/api/v1/jobs/job_1%3Ftest", undefined],
      ["GET", "/api/v1/jobs/job_1/resume?limit=4&max_chars=800", undefined],
      ["POST", "/api/v1/jobs/job_1/checkpoint", checkpoint],
    ]);
  });

  it("surfaces checkpoint conflicts with the server's current version and checkpoint", async () => {
    const body = {
      detail: {
        message: "Job version conflict",
        current_version: 2,
        latest_checkpoint: { summary: "Reviewed" },
      },
    };
    const client = new BrainClient({
      fetch: async () => ({ ok: false, status: 409, text: async () => JSON.stringify(body) }),
    });
    await assert.rejects(
      client.checkpointJob("job_1", { expected_version: 1, summary: "Stale" }),
      { message: `OpenBrain API error (409): ${JSON.stringify(body)}` },
    );
  });

  it("uses the agent registry and agent-run routes", async () => {
    const run = { id: "run_1", status: "pending", children: [] };
    const agent = { key: "verifier", enabled: false };
    const action = { id: "act_1", status: "pending" };
    const calls = [];
    const responses = [[agent], agent, run, [run], run, run, action];
    const client = new BrainClient({
      apiKey: "test-key",
      fetch: async (url, options) => {
        const parsed = new URL(url);
        const body = options.body === undefined ? undefined : JSON.parse(options.body);
        calls.push([options.method, parsed.pathname + parsed.search, body]);
        return { ok: true, status: 200, json: async () => responses.shift() };
      },
    });
    const dispatch = { job_id: "job_1", agent: "auto", idempotency_key: "handoff-1", fanout_budget: 2 };
    const delivery = { tool_name: "slack_post_message", payload: { channel: "C1" } };
    assert.deepEqual(await client.listAgentDefinitions(), [agent]);
    assert.deepEqual(await client.updateAgentDefinition("verifier", { enabled: false }), agent);
    assert.deepEqual(await client.dispatchAgentRun(dispatch), run);
    assert.deepEqual(await client.listAgentRuns({ limit: 5, job_id: "job_1" }), [run]);
    assert.deepEqual(await client.inspectAgentRun("run_1?x"), run);
    assert.deepEqual(await client.cancelAgentRun("run_1"), run);
    assert.deepEqual(await client.stageAgentRunDelivery("run_1", delivery), action);
    assert.deepEqual(calls, [
      ["GET", "/api/v1/agents", undefined],
      ["PATCH", "/api/v1/agents/verifier", { enabled: false }],
      ["POST", "/api/v1/agent-runs", dispatch],
      ["GET", "/api/v1/agent-runs?limit=5&job_id=job_1", undefined],
      ["GET", "/api/v1/agent-runs/run_1%3Fx", undefined],
      ["POST", "/api/v1/agent-runs/run_1/cancel", undefined],
      ["POST", "/api/v1/agent-runs/run_1/deliveries", delivery],
    ]);
  });

  it("uses the outside-worker routes", async () => {
    const calls = [];
    const work = { work_id: "run_9", lease_token: "t".repeat(32) };
    const landed = { work_id: "run_9", status: "completed", duplicate: false, dropped: [] };
    const responses = [[], { work, offered: 1 }, { work_id: "run_9", status: "running" }, landed, landed];
    const client = new BrainClient({
      apiKey: "test-key",
      fetch: async (url, options) => {
        const parsed = new URL(url);
        const body = options.body === undefined ? undefined : JSON.parse(options.body);
        calls.push([options.method, parsed.pathname + parsed.search, body]);
        return { ok: true, status: 200, json: async () => responses.shift() };
      },
    });
    const claim = { worker_id: "codex-1", client: "codex", agents: ["researcher"] };
    const beat = { lease_token: work.lease_token, progress: "Reading" };
    const result = { lease_token: work.lease_token, output: { findings: [{ question: "Q", knowledge_ids: ["know_1"] }] } };
    const release = { lease_token: work.lease_token, reason: "Closing" };
    assert.deepEqual(await client.listAgentWork({ limit: 5 }), []);
    assert.deepEqual((await client.claimAgentWork(claim)).work, work);
    assert.equal((await client.heartbeatAgentWork("run_9", beat)).status, "running");
    assert.deepEqual(await client.submitAgentWorkResult("run_9?x", result), landed);
    assert.deepEqual(await client.releaseAgentWork("run_9", release), landed);
    assert.deepEqual(calls, [
      ["GET", "/api/v1/agent-work?limit=5", undefined],
      ["POST", "/api/v1/agent-work/claim", claim],
      ["POST", "/api/v1/agent-work/run_9/heartbeat", beat],
      ["POST", "/api/v1/agent-work/run_9%3Fx/result", result],
      ["POST", "/api/v1/agent-work/run_9/release", release],
    ]);
  });

  it("uses the connected-tool routes and payloads", async () => {
    const calls = [];
    const fakeFetch = async (url, options) => {
      const parsedUrl = new URL(String(url));
      const body = options.body === undefined ? undefined : JSON.parse(options.body);
      calls.push({
        method: options.method,
        path: parsedUrl.pathname,
        query: parsedUrl.searchParams.toString(),
        body,
        headers: options.headers,
      });

      let result = {};
      if (parsedUrl.pathname === "/api/v1/tools/GOOGLE_GMAIL_SEARCH") {
        result = { risk: "read" };
      } else if (parsedUrl.pathname === "/api/v1/tools/GOOGLE_GMAIL_SEND") {
        result = { risk: "external-send" };
      } else if (parsedUrl.pathname === "/api/v1/tool-calls") {
        result = [{ id: "call_1" }, { id: "call_2" }];
      } else if (parsedUrl.pathname === "/api/v1/staged-actions" && options.method === "GET") {
        result = [
          { id: "sta_1", status: "PENDING" },
          { id: "sta_2", status: "EXECUTED" },
        ];
      } else if (parsedUrl.pathname === "/api/v1/staged-actions" && options.method === "POST") {
        result = { id: "sta_3", status: "PENDING" };
      } else if (parsedUrl.pathname === "/api/v1/tools/GOOGLE_GMAIL_SEARCH/run") {
        result = { tool: "GOOGLE_GMAIL_SEARCH", untrusted: true, data: {} };
      } else if (parsedUrl.pathname === "/api/v1/webhooks") {
        result = { id: "whk_1", secret: "one-time" };
      } else if (parsedUrl.pathname === "/api/v1/admin/vault/status") {
        result = { active_kid: "k1", keys: ["k1"], entries_by_kid: {}, legacy_entries: 0 };
      }

      return {
        ok: true,
        status: 200,
        json: async () => result,
      };
    };
    const client = new BrainClient({
      baseUrl: "https://brain.example",
      apiKey: "brain-token",
      workspaceId: "workspace-1",
      fetch: fakeFetch,
    });

    await client.plugins();
    await client.setPlugin("google", { enabled: true, services: ["gmail"] });
    await client.connections("google");
    await client.connectToken("google", "work", "provider-token");
    await client.startOAuth("google", "work");
    await client.revokeConnection("google", "con_1");
    await client.syncJobs();
    await client.createSyncJob({
      connection_id: "con_1",
      service: "gmail",
      sensitivity: "private",
      interval_minutes: 30,
    });
    await client.runSyncJob("syn_1");
    await client.deleteSyncJob("syn_1");
    await client.startPush("syn_1");
    await client.stopPush("syn_1");
    await client.triggers();
    await client.findTools("gmail", "google");
    await client.toolSchema("GOOGLE_GMAIL_SEARCH");
    const read = await client.runTool("GOOGLE_GMAIL_SEARCH", "con_1", { query: "in:inbox" });
    const staged = await client.runTool("GOOGLE_GMAIL_SEND", "con_1", { subject: "Hello" });
    assert.equal(read.untrusted, true);
    assert.equal(staged.id, "sta_3");
    assert.deepEqual(await client.toolCalls(1), [{ id: "call_1" }]);
    assert.deepEqual(await client.stagedActions("pending"), [{ id: "sta_1", status: "PENDING" }]);
    await client.approveAction("sta_1", "a".repeat(64));
    await client.rejectAction("sta_1");
    await client.toolGrants();
    await client.grantTools("cred_1", "con_1", ["GOOGLE_GMAIL_SEARCH"]);
    await client.revokeGrant("tgr_1");
    await client.webhooks();
    await client.createWebhook("Deploy", "webhook:deploy", "github");
    await client.deleteWebhook("whk_1");
    await client.mcpServers();
    await client.mcpCatalog();
    await client.connectMcpCatalog("notion", "work");
    await client.connectMcpCatalog("linear");
    await client.pluginOAuthApp("google");
    await client.setPluginOAuthApp("google", "client-id", "client-secret");
    await client.setPluginOAuthApp("google", "client-id");
    await client.deletePluginOAuthApp("google");
    await client.addMcpServer("GitHub", "github", "https://mcp.example/mcp", "token");
    await client.refreshMcpServer("mcs_1");
    await client.setMcpTool("mcs_1", "mct_1", "enabled", "read");
    await client.enableMcpServerTools("mcs_1", "read");
    await client.deleteMcpServer("mcs_1");
    await client.toolPolicies();
    await client.createToolPolicy({
      name: "MCP_GITHUB_*",
      tool_pattern: "MCP_GITHUB_*",
      effect: "deny",
      recipient_domains: ["example.com"],
      applies_to: "agent_keys",
      enabled: true,
    });
    await client.deleteToolPolicy("tpl_1");
    await client.vaultStatus();

    assert.ok(calls.every((call) => call.headers["X-Brain-Workspace"] === "workspace-1"));
    assert.deepEqual(
      calls.map(({ method, path, query, body }) => ({ method, path, query, body })),
      [
        { method: "GET", path: "/api/v1/plugins", query: "", body: undefined },
        {
          method: "PATCH",
          path: "/api/v1/plugins/google",
          query: "",
          body: { enabled: true, services: ["gmail"] },
        },
        { method: "GET", path: "/api/v1/plugins/google/connections", query: "", body: undefined },
        {
          method: "POST",
          path: "/api/v1/plugins/google/connections",
          query: "",
          body: { alias: "work", access_token: "provider-token" },
        },
        {
          method: "POST",
          path: "/api/v1/plugins/google/oauth/start",
          query: "",
          body: { alias: "work" },
        },
        {
          method: "DELETE",
          path: "/api/v1/plugins/google/connections/con_1",
          query: "",
          body: undefined,
        },
        { method: "GET", path: "/api/v1/sync-jobs", query: "", body: undefined },
        {
          method: "POST",
          path: "/api/v1/sync-jobs",
          query: "",
          body: {
            connection_id: "con_1",
            service: "gmail",
            sensitivity: "private",
            interval_minutes: 30,
          },
        },
        { method: "POST", path: "/api/v1/sync-jobs/syn_1/run", query: "", body: undefined },
        { method: "DELETE", path: "/api/v1/sync-jobs/syn_1", query: "", body: undefined },
        { method: "POST", path: "/api/v1/sync-jobs/syn_1/push", query: "", body: undefined },
        { method: "DELETE", path: "/api/v1/sync-jobs/syn_1/push", query: "", body: undefined },
        { method: "GET", path: "/api/v1/triggers", query: "", body: undefined },
        {
          method: "GET",
          path: "/api/v1/tools",
          query: "query=gmail&plugin=google",
          body: undefined,
        },
        { method: "GET", path: "/api/v1/tools/GOOGLE_GMAIL_SEARCH", query: "", body: undefined },
        { method: "GET", path: "/api/v1/tools/GOOGLE_GMAIL_SEARCH", query: "", body: undefined },
        {
          method: "POST",
          path: "/api/v1/tools/GOOGLE_GMAIL_SEARCH/run",
          query: "",
          body: { connection_id: "con_1", arguments: { query: "in:inbox" } },
        },
        { method: "GET", path: "/api/v1/tools/GOOGLE_GMAIL_SEND", query: "", body: undefined },
        {
          method: "POST",
          path: "/api/v1/staged-actions",
          query: "",
          body: {
            tool_name: "GOOGLE_GMAIL_SEND",
            connection_id: "con_1",
            payload: { subject: "Hello" },
          },
        },
        { method: "GET", path: "/api/v1/tool-calls", query: "", body: undefined },
        { method: "GET", path: "/api/v1/staged-actions", query: "", body: undefined },
        {
          method: "POST",
          path: "/api/v1/staged-actions/sta_1/approve",
          query: "",
          body: { payload_sha256: "a".repeat(64) },
        },
        {
          method: "POST",
          path: "/api/v1/staged-actions/sta_1/reject",
          query: "",
          body: undefined,
        },
        { method: "GET", path: "/api/v1/tool-grants", query: "", body: undefined },
        {
          method: "POST",
          path: "/api/v1/tool-grants",
          query: "",
          body: {
            credential_id: "cred_1",
            connection_id: "con_1",
            tools: ["GOOGLE_GMAIL_SEARCH"],
          },
        },
        { method: "DELETE", path: "/api/v1/tool-grants/tgr_1", query: "", body: undefined },
        { method: "GET", path: "/api/v1/webhooks", query: "", body: undefined },
        {
          method: "POST",
          path: "/api/v1/webhooks",
          query: "",
          body: { name: "Deploy", channel: "webhook:deploy", format: "github" },
        },
        { method: "DELETE", path: "/api/v1/webhooks/whk_1", query: "", body: undefined },
        { method: "GET", path: "/api/v1/mcp-servers", query: "", body: undefined },
        { method: "GET", path: "/api/v1/mcp-catalog", query: "", body: undefined },
        {
          method: "POST",
          path: "/api/v1/mcp-catalog/notion/connect",
          query: "",
          body: { alias: "work" },
        },
        {
          method: "POST",
          path: "/api/v1/mcp-catalog/linear/connect",
          query: "",
          body: {},
        },
        {
          method: "GET",
          path: "/api/v1/plugins/google/oauth-app",
          query: "",
          body: undefined,
        },
        {
          method: "PUT",
          path: "/api/v1/plugins/google/oauth-app",
          query: "",
          body: { client_id: "client-id", client_secret: "client-secret" },
        },
        {
          method: "PUT",
          path: "/api/v1/plugins/google/oauth-app",
          query: "",
          body: { client_id: "client-id" },
        },
        {
          method: "DELETE",
          path: "/api/v1/plugins/google/oauth-app",
          query: "",
          body: undefined,
        },
        {
          method: "POST",
          path: "/api/v1/mcp-servers",
          query: "",
          body: {
            name: "GitHub",
            slug: "github",
            url: "https://mcp.example/mcp",
            auth_type: "token",
          },
        },
        { method: "POST", path: "/api/v1/mcp-servers/mcs_1/refresh", query: "", body: undefined },
        {
          method: "PATCH",
          path: "/api/v1/mcp-servers/mcs_1/tools/mct_1",
          query: "",
          body: { status: "enabled", risk: "read" },
        },
        {
          method: "POST",
          path: "/api/v1/mcp-servers/mcs_1/tools/enable",
          query: "",
          body: { scope: "read" },
        },
        { method: "DELETE", path: "/api/v1/mcp-servers/mcs_1", query: "", body: undefined },
        { method: "GET", path: "/api/v1/tool-policies", query: "", body: undefined },
        {
          method: "POST",
          path: "/api/v1/tool-policies",
          query: "",
          body: {
            name: "MCP_GITHUB_*",
            tool_pattern: "MCP_GITHUB_*",
            effect: "deny",
            recipient_domains: ["example.com"],
            applies_to: "agent_keys",
            enabled: true,
          },
        },
        { method: "DELETE", path: "/api/v1/tool-policies/tpl_1", query: "", body: undefined },
        { method: "GET", path: "/api/v1/admin/vault/status", query: "", body: undefined },
      ],
    );
  });
});
