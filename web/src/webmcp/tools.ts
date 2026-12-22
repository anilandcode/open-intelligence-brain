import type { BrainClient } from "../client";
import { liveViews, type View } from "../routes";

type Schema = Record<string, unknown>;
export type PageTool = {
  name: string;
  title: string;
  description: string;
  inputSchema: Schema;
  outputSchema: Schema;
  annotations: { readOnlyHint?: boolean; untrustedContentHint?: boolean; consequentialHint?: boolean };
  execute: (input: Record<string, unknown>) => Promise<unknown>;
};

type Actions = { navigate: (view: View, record?: string) => void; refresh: () => Promise<void> };

const text = (description: string, extra: Schema = {}) => ({ type: "string", description, ...extra });
const object = (properties: Schema, required: string[] = []) => ({ type: "object", properties, required, additionalProperties: false });
const list = (properties: Schema) => object({ items: { type: "array", items: object(properties) } }, ["items"]);

function requireText(value: unknown, name: string, min = 1, max = 100_000): string {
  const result = typeof value === "string" ? value.trim() : "";
  if (result.length < min || result.length > max) throw new Error(`"${name}" must be ${min} to ${max} characters.`);
  return result;
}

/**
 * What a browser agent may do on this page. It acts as the signed-in person,
 * through the same API and the same scopes. Approving, rejecting, deleting and
 * managing access are left out on purpose: those stay with a person.
 */
export function brainTools(client: BrainClient, { navigate, refresh }: Actions): PageTool[] {
  return [
    {
      name: "search_knowledge",
      title: "Search approved knowledge",
      description: "Search facts a person has approved. Returns each statement with its source title and exact excerpt.",
      inputSchema: object({ query: text("What to look for"), limit: { type: "integer", minimum: 1, maximum: 25, default: 8 } }, ["query"]),
      outputSchema: list({ id: text("Fact id"), statement: text("Approved wording"), type: text("Kind of fact"), source: text("Source title"), excerpt: text("Exact evidence"), stale: { type: "boolean" } }),
      annotations: { readOnlyHint: true, untrustedContentHint: true },
      execute: async (input) => {
        const limit = Math.min(25, Math.max(1, Math.trunc(Number(input.limit)) || 8));
        const rows = await client.knowledge(requireText(input.query, "query", 1, 500), { limit });
        return { items: rows.map((row) => ({ id: row.id, statement: row.statement, type: row.type, source: row.source_title, excerpt: row.source_excerpt, stale: row.stale })) };
      },
    },
    {
      name: "ask_brain",
      title: "Ask the Brain",
      description: "Ask a question answered only from approved knowledge, with citations. grounded is false when the Brain does not know.",
      inputSchema: object({ question: text("A full question") }, ["question"]),
      outputSchema: object({ answer: text("Answer"), grounded: { type: "boolean" }, citations: { type: "array", items: object({ knowledge_id: text("Fact id"), source: text("Source title"), excerpt: text("Exact evidence") }) } }, ["answer", "grounded", "citations"]),
      // Unanswered questions are recorded, so this is not strictly read-only.
      annotations: { readOnlyHint: false, untrustedContentHint: true },
      execute: async (input) => {
        const result = await client.chat(requireText(input.question, "question", 3, 1000));
        return { answer: result.answer, grounded: result.grounded, citations: result.citations.map((row) => ({ knowledge_id: row.knowledge_id, source: row.source_title, excerpt: row.excerpt })) };
      },
    },
    {
      name: "list_pending_reviews",
      title: "List proposals waiting for review",
      description: "List unapproved proposals. They are not facts yet. Only a person can approve or reject them, on the Review screen.",
      inputSchema: object({}),
      outputSchema: list({ id: text("Proposal id"), statement: text("Proposed wording"), type: text("Kind"), source: text("Source title") }),
      annotations: { readOnlyHint: true, untrustedContentHint: true },
      execute: async () => ({ items: (await client.proposals()).slice(0, 50).map((row) => ({ id: row.id, statement: row.statement, type: row.type, source: row.source_title })) }),
    },
    {
      name: "capture_source",
      title: "Capture a source",
      description: "Save original text as a private source. Ideas found in it wait in Review; nothing becomes knowledge until a person approves it.",
      inputSchema: object({ title: text("Short title"), content: text("The original text, unedited", { minLength: 20 }) }, ["title", "content"]),
      outputSchema: object({ source_id: text("Source id"), status: text("What happens next") }, ["source_id", "status"]),
      annotations: { readOnlyHint: false },
      execute: async (input) => {
        const source = await client.createSource({ title: requireText(input.title, "title", 1, 200), content: requireText(input.content, "content", 20), kind: "note", sensitivity: "private" });
        await refresh();
        return { source_id: source.id, status: "Saved. Proposals are waiting for a person in Review." };
      },
    },
    {
      name: "open_view",
      title: "Open a screen",
      description: "Show a screen of this console to the person.",
      inputSchema: object({ view: { type: "string", enum: [...liveViews] }, record: text("Optional id of the fact or source to open") }, ["view"]),
      outputSchema: object({ opened: text("Screen now showing") }, ["opened"]),
      annotations: { readOnlyHint: true },
      execute: async (input) => {
        const view = liveViews.find((item) => item === input.view);
        if (!view) throw new Error(`Unknown screen. Use one of: ${liveViews.join(", ")}.`);
        navigate(view, typeof input.record === "string" && input.record ? input.record : undefined);
        return { opened: view };
      },
    },
  ];
}
