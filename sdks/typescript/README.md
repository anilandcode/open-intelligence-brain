# @openbrain/sdk

The official TypeScript/JavaScript client for [Open Intelligence Brain](https://github.com/anilandcode/open-intelligence-brain).

## Features

- **Bi-Temporal Memory**: Query what your agent knew at any point in history (`as_of`).
- **Verbatim Span Provenance**: Strict citation links to exact source characters.
- **Fast Review & Batch Governance**: Approve or reject memory proposals individually or in batches.
- **Full Type Definitions**: Strict TypeScript types for sources, proposals, knowledge, and citations.
- **Zero Heavy Dependencies**: Built on standard `fetch`.

## Installation

The SDK is not published to npm. Build it from a repository checkout, run from the repository root, then install it into your project by path:

```bash
npm --prefix sdks/typescript ci
npm --prefix sdks/typescript run build
npm --prefix /path/to/your-project install "$PWD/sdks/typescript"
```

## Quickstart

```typescript
import { BrainClient } from "@openbrain/sdk";

const brain = new BrainClient({
  baseUrl: "http://localhost:8000",
  apiKey: "your-token",
});

// 1. Ingest raw content into immutable source history
const source = await brain.add({
  content: "PostgreSQL 16 is our designated production database standard.",
  title: "Engineering Architecture Decision Record 004",
  kind: "decision",
});

// 2. Search canonical knowledge (with optional time-travel)
const memories = await brain.search({
  query: "database standard",
  // as_of: new Date("2024-01-01T00:00:00Z"), // time-travel
});

// 3. Grounded question answering with citations
const { answer, citations, grounded } = await brain.ask("What database do we use?");
console.log(answer);
citations.forEach((c) => {
  console.log(`- [${c.source_title}] "${c.excerpt}"`);
});

// 4. Batch approve pending proposals
const pending = await brain.proposals("proposed");
if (pending.length > 0) {
  const result = await brain.batchApprove(pending.map((p) => p.id));
  console.log(`Approved ${result.approved} proposals.`);
}
```

For person-only connector administration, provide a human session instead of
`apiKey`:

```typescript
const brain = new BrainClient({ baseUrl: "http://localhost:8000", session: humanSession });
```

After console sign-in, `POST /api/v1/auth/login` returns the session that the
console stores in tab `sessionStorage` under `brain.session`. In Chrome or
Chromium DevTools Console, copy it with
`copy(sessionStorage.getItem("brain.session"))`. The client sends
`X-Brain-Session`; `apiKey` and `session` are mutually exclusive.

## Connected tools

The SDK wraps the existing plugin and tool routes. Provider credentials stay in
the server-side vault. Read results are untrusted provider content; write calls
return a staged action for owner approval.

```typescript
const plugins = await brain.plugins();
await brain.setPlugin("google", { enabled: true, services: ["gmail"] });
const connections = await brain.connections("google");
const tools = await brain.findTools("gmail", "google");

const result = await brain.runTool(
  "GOOGLE_GMAIL_SEARCH",
  connections[0].id,
  { query: "from:alice@example.com" },
);

if ("untrusted" in result && result.untrusted) {
  console.log("Untrusted provider result:", result.data);
} else if ("payload_sha256" in result) {
  console.log("Waiting for owner approval:", result.id);
}

const catalog = await brain.mcpCatalog();
const notion = catalog.entries.find((app) => app.slug === "notion");
if (notion) {
  const { authorization_url } = await brain.connectMcpCatalog(notion.slug, "work");
  // Redirect the owner to authorization_url.
}

const oauthApp = await brain.pluginOAuthApp("google");
console.log(oauthApp.client_id, oauthApp.has_secret); // Secret material is never returned.
await brain.setPluginOAuthApp("google", googleClientId, googleClientSecret);
await brain.enableMcpServerTools(serverId, "read");
```

Other methods cover OAuth and token connections, sync jobs and push triggers,
tool grants, staged-action decisions, webhooks, reviewed MCP servers, tool
policies, and vault status. Workspace OAuth app secrets are write-only in
responses and should be supplied from a secure secret store. Bulk MCP enable
only turns on eligible pending-review definitions; flagged definitions remain
disabled for individual review, and writes still require approval.
`approveAction(id, payloadSha256)` pins the staged payload digest; callers
should obtain the digest from `stagedActions()` and present the rendered
request to a human before approving.

## License

Apache-2.0
