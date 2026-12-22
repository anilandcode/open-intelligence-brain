import { afterEach, describe, expect, it, vi } from "vitest";
import type { BrainClient } from "../client";
import { registerPageTools } from "./register";
import { brainTools } from "./tools";

const actions = () => ({ navigate: vi.fn(), refresh: vi.fn(async () => undefined) });
const client = (over: object = {}) => over as unknown as BrainClient;
const tool = (name: string, c: BrainClient, a = actions()) => brainTools(c, a).find((item) => item.name === name)!;

afterEach(() => {
  Reflect.deleteProperty(window, "toolManager");
  Reflect.deleteProperty(document, "modelContext");
});

describe("WebMCP tools", () => {
  it("never offers an agent a way to approve, reject or delete", () => {
    const names = brainTools(client(), actions()).map((item) => item.name);
    expect(names).toEqual(["search_knowledge", "ask_brain", "list_pending_reviews", "capture_source", "open_view"]);
    expect(names.join(" ")).not.toMatch(/approve|reject|delete|revoke|token/);
  });

  it("clamps the search limit and refuses an empty query", async () => {
    const knowledge = vi.fn(async () => []);
    const search = tool("search_knowledge", client({ knowledge }));
    await search.execute({ query: "pricing", limit: 900 });
    expect(knowledge).toHaveBeenCalledWith("pricing", { limit: 25 });
    await expect(search.execute({ query: " " })).rejects.toThrow("query");
  });

  it("captures as a private source and refreshes the queue", async () => {
    const createSource = vi.fn(async () => ({ id: "src_1" }));
    const a = actions();
    await tool("capture_source", client({ createSource }), a).execute({ title: "Call", content: "We agreed to renew in March." });
    expect(createSource).toHaveBeenCalledWith(expect.objectContaining({ sensitivity: "private", kind: "note" }));
    expect(a.refresh).toHaveBeenCalledOnce();
  });

  it("opens only known screens", async () => {
    const a = actions();
    const open = tool("open_view", client(), a);
    await expect(open.execute({ view: "javascript:alert(1)" })).rejects.toThrow("Unknown screen");
    await open.execute({ view: "inbox" });
    expect(a.navigate).toHaveBeenCalledWith("inbox", undefined);
  });
});

describe("WebMCP registration", () => {
  it("does nothing in a browser without WebMCP", () => {
    expect(() => registerPageTools(brainTools(client(), actions()))()).not.toThrow();
  });

  it("uses the shipped document.modelContext shape and removes tools on cleanup", () => {
    const registerTool = vi.fn();
    Object.defineProperty(document, "modelContext", { configurable: true, value: { registerTool } });
    const stop = registerPageTools(brainTools(client(), actions()));
    expect(registerTool).toHaveBeenCalledTimes(5);
    const [definition, options] = registerTool.mock.calls[0];
    expect(definition).toMatchObject({ name: "search_knowledge", description: expect.any(String), annotations: { readOnlyHint: true } });
    stop();
    expect(options.signal.aborted).toBe(true);
  });

  it("prefers window.toolManager and nests the descriptions as the specification asks", () => {
    const modern = vi.fn();
    const shipped = vi.fn();
    Object.defineProperty(window, "toolManager", { configurable: true, value: { registerTool: modern } });
    Object.defineProperty(document, "modelContext", { configurable: true, value: { registerTool: shipped } });
    registerPageTools(brainTools(client(), actions()));
    expect(shipped).not.toHaveBeenCalled();
    expect(modern.mock.calls[0][0]).toMatchObject({ name: "search_knowledge", naturalLanguageProperties: { description: expect.any(String), outputSchema: { type: "object" } } });
    expect(modern.mock.calls[0][0]).not.toHaveProperty("description");
  });

  it("keeps the console running when the browser refuses a tool", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    Object.defineProperty(document, "modelContext", { configurable: true, value: { registerTool: () => { throw new Error("no"); } } });
    expect(() => registerPageTools(brainTools(client(), actions()))).not.toThrow();
    expect(warn).toHaveBeenCalledTimes(5);
    warn.mockRestore();
  });
});
