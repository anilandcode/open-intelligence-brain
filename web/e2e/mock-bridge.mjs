/**
 * Local loopback mcp-auth-bridge stub for the Open Brain launch E2E suite.
 *
 * Implements the exact HTTP contract consumed by api/brain/bridge_client.py so
 * Playwright tests exercise the real FastAPI backend and React console without
 * external provider credentials or any outbound network traffic.
 */

import http from "node:http";
import { URL } from "node:url";

const HOST = "127.0.0.1";
const PORT = Number(process.env.E2E_BRIDGE_PORT || "8799");
const EXPECTED_TOKEN = process.env.E2E_BRIDGE_TOKEN || "local-e2e-bridge-token";
const WEB_ORIGIN = (process.env.E2E_WEB_URL || "http://localhost:5173").replace(/\/$/, "");

function createDefaultAccounts() {
  return [
    {
      connected_account_id: "cac_e2e_linkedin",
      toolkit_slug: "linkedin",
      alias: "personal-linkedin",
      provider_account_id: "li-e2e-001",
      display_name: "Local Demo LinkedIn",
      status: "ACTIVE",
      expires_at: null,
      access_token: "REDACTED_E2E_TOKEN",
    },
    {
      connected_account_id: "cac_e2e_x",
      toolkit_slug: "x",
      alias: "personal-x",
      provider_account_id: "x-e2e-001",
      display_name: "Local Demo X",
      status: "ACTIVE",
      expires_at: null,
      access_token: "REDACTED_E2E_TOKEN",
    },
  ];
}

let accounts = createDefaultAccounts();
let sessions = new Map();
let calls = [];
let sessionSeq = 1;
let postSeq = 1;

function sendJson(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Content-Length": Buffer.byteLength(data),
  });
  res.end(data);
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    let raw = "";
    req.on("data", (chunk) => {
      raw += chunk;
      if (raw.length > 1_000_000) {
        reject(new Error("payload_too_large"));
      }
    });
    req.on("end", () => {
      if (!raw) {
        resolve({});
        return;
      }
      try {
        resolve(JSON.parse(raw));
      } catch (err) {
        reject(err);
      }
    });
    req.on("error", reject);
  });
}

function isAuthorized(req) {
  const header = req.headers.authorization || "";
  return header === `Bearer ${EXPECTED_TOKEN}`;
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || "/", `http://${HOST}:${PORT}`);
  const method = req.method || "GET";
  const path = url.pathname;

  if (method === "GET" && path === "/health") {
    return sendJson(res, 200, { status: "ok", mode: "local-e2e-mock-bridge" });
  }

  if (method === "GET" && path === "/__e2e/calls") {
    return sendJson(res, 200, { calls });
  }

  if (method === "POST" && path === "/__e2e/reset") {
    accounts = createDefaultAccounts();
    sessions = new Map();
    calls = [];
    sessionSeq = 1;
    postSeq = 1;
    return sendJson(res, 200, { ok: true });
  }

  if (!isAuthorized(req)) {
    return sendJson(res, 401, { error: "unauthorized" });
  }

  let body = {};
  if (method !== "GET" && method !== "HEAD") {
    try {
      body = await readJson(req);
    } catch {
      return sendJson(res, 400, { error: "invalid_json" });
    }
  }

  if (method === "GET" && path === "/v1/connected_accounts") {
    const userId = url.searchParams.get("user_id") || "";
    calls.push({ kind: "list_accounts", user_id: userId });
    return sendJson(res, 200, { accounts });
  }

  if (method === "POST" && path === "/v1/connected_accounts/link") {
    calls.push({ kind: "start_link", body });
    const sessionUri = `su_e2e_${sessionSeq++}`;
    return sendJson(res, 200, {
      authorization_url: `${WEB_ORIGIN}/?session_uri=${encodeURIComponent(sessionUri)}#/console/connections`,
      session_uri: sessionUri,
    });
  }

  if (method === "POST" && path === "/v1/connected_accounts/complete_auth") {
    calls.push({ kind: "complete_auth", body });
    return sendJson(res, 200, {
      connected_account_id: accounts[0].connected_account_id,
      status: "ACTIVE",
    });
  }

  const renameMatch = path.match(/^\/v1\/connected_accounts\/([^/]+)$/);
  if (method === "PATCH" && renameMatch) {
    const accountId = decodeURIComponent(renameMatch[1]);
    const target = accounts.find((item) => item.connected_account_id === accountId);
    if (!target) {
      return sendJson(res, 404, { error: "not_found" });
    }
    const nextAlias = String(body.alias || "").trim();
    if (accounts.some((item) => item.connected_account_id !== accountId && item.alias === nextAlias)) {
      return sendJson(res, 409, { error: "alias_taken" });
    }
    target.alias = nextAlias;
    calls.push({ kind: "rename_alias", account_id: accountId, alias: nextAlias });
    return sendJson(res, 200, { connected_account_id: accountId, alias: nextAlias });
  }

  const authConfigMatch = path.match(/^\/v1\/auth_configs\/([^/]+)$/);
  if (method === "PUT" && authConfigMatch) {
    const toolkitSlug = decodeURIComponent(authConfigMatch[1]);
    calls.push({ kind: "set_app_credentials", toolkit_slug: toolkitSlug, client_id: body.client_id });
    return sendJson(res, 200, {
      toolkit_slug: toolkitSlug,
      client_id: body.client_id || "",
      environment: body.environment || "production",
      scopes: body.scopes ?? null,
      saved: true,
    });
  }

  if (method === "POST" && path === "/v1/mcp_sessions") {
    const sessionId = `ms_e2e_${sessionSeq++}`;
    sessions.set(sessionId, {
      user_id: body.user_id || "",
      pinned_aliases: Array.isArray(body.pinned_aliases) ? body.pinned_aliases : [],
    });
    calls.push({ kind: "create_mcp_session", session_id: sessionId, body });
    return sendJson(res, 200, { session_id: sessionId });
  }

  const mcpCallMatch = path.match(/^\/mcp\/s\/([^/]+)$/);
  if (method === "POST" && mcpCallMatch) {
    const sessionId = decodeURIComponent(mcpCallMatch[1]);
    const session = sessions.get(sessionId);
    if (!session) {
      return sendJson(res, 404, { error: "session_not_found" });
    }
    const params = body.params || {};
    const toolName = String(params.name || "");
    const args = params.arguments || {};
    const text = typeof args.text === "string" ? args.text : "";
    const id = body.id ?? 1;

    calls.push({
      kind: "call_tool",
      session_id: sessionId,
      tool_name: toolName,
      arguments: args,
      pinned_aliases: session.pinned_aliases,
    });

    if (text.includes("[FAIL_BRIDGE]") || args.account === "broken-account") {
      return sendJson(res, 200, {
        jsonrpc: "2.0",
        id,
        error: {
          code: 502,
          message: "provider_rate_limited",
        },
      });
    }

    const urn =
      toolName === "LINKEDIN_CREATE_POST"
        ? `urn:li:share:e2e-${postSeq++}`
        : `urn:x:post:e2e-${postSeq++}`;

    return sendJson(res, 200, {
      jsonrpc: "2.0",
      id,
      result: {
        content: [
          {
            type: "text",
            text: JSON.stringify({ data: { id: urn } }),
          },
        ],
        isError: false,
      },
    });
  }

  return sendJson(res, 404, { error: "not_found" });
});

server.listen(PORT, HOST, () => {
  console.log(`[mock-bridge] listening on http://${HOST}:${PORT}`);
});

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => {
    server.close(() => process.exit(0));
  });
}
