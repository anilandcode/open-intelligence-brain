import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { GraphMap } from "./GraphMap";
import { buildTree, prettyLabel } from "./graphTree";
import { BrainClientContext, type BrainClient } from "./client";
import { createDemoClient } from "./demo";
import type { Graph, GraphDocument } from "./api";

const doc = (id: string, title: string, memories: string[]): GraphDocument => ({
  id, title, summary: `${title} summary`, documentType: "note", createdAt: "", updatedAt: "",
  memories: memories.map((memory, i) => ({ id: `${id}-m${i}`, memory, content: null, version: 1, memoryRelations: {} })),
});

const graph: Graph = {
  documents: [
    doc("s1", "Projects — HuntOS — TECH_SPEC", ["**Primary:** lead scoring"]),
    doc("s2", "Projects — HuntOS — VISION", ["Work in metro batches"]),
    doc("s3", "Projects — Flowmarc — Flowmarc — Growth Plan", ["Publish weekly"]),
    doc("s4", "Antigravity session capture", ["A person approves knowledge"]),
  ],
  edges: [{ source: "s1-m0", target: "s2-m0", edgeType: "extends" }],
};

describe("graph tree", () => {
  it("groups sources by area and topic, collapsing single-source topics", () => {
    const tree = buildTree(graph.documents);
    expect(tree.children.map((a) => a.label)).toEqual(["Projects", "Other"]);
    const projects = tree.children[0];
    expect(projects.children.map((c) => [c.kind, c.label])).toEqual([["topic", "HuntOS"], ["source", "Flowmarc"]]);
    expect(projects.children[0].children.map((s) => s.label)).toEqual(["Tech spec", "Vision"]);
    expect(tree.facts).toBe(4);
  });

  it("makes shouty file names readable", () => {
    expect(prettyLabel("HUNT-OS-PRODUCT-UPGRADE-PLAN")).toBe("Hunt os product upgrade plan");
    expect(prettyLabel("Product Roadmap")).toBe("Product Roadmap");
  });
});

describe("graph map", () => {
  it("shows areas and topics first, then a source's facts in a side panel without markdown", async () => {
    const client = { ...createDemoClient(), graph: async () => graph } as BrainClient;
    render(<BrainClientContext.Provider value={client}><GraphMap onOpenFact={vi.fn()} /></BrainClientContext.Provider>);
    const topic = await screen.findByRole("button", { name: /^HuntOS, 2 facts, collapsed/ });
    expect(screen.queryByRole("button", { name: /^Tech spec/ })).toBeNull();
    expect(screen.queryByText(/lead scoring/)).toBeNull();
    fireEvent.click(topic);
    fireEvent.click(await screen.findByRole("button", { name: /^Tech spec, 1 fact/ }));
    const panel = await screen.findByRole("complementary", { name: "Source details" });
    expect(panel.textContent).toContain("Primary: lead scoring");
    expect(panel.textContent).not.toContain("**");
  });

  it("dims sources that do not match the search", async () => {
    const client = { ...createDemoClient(), graph: async () => graph } as BrainClient;
    render(<BrainClientContext.Provider value={client}><GraphMap onOpenFact={vi.fn()} /></BrainClientContext.Provider>);
    await screen.findByRole("button", { name: /^HuntOS/ });
    fireEvent.change(screen.getByPlaceholderText("Find a source or fact…"), { target: { value: "metro" } });
    await waitFor(() => expect(screen.getByText("1 source matches")).toBeTruthy());
    expect(screen.getByRole("button", { name: /^Vision/ }).className).not.toContain("is-dim");
    expect(screen.getByRole("button", { name: /^Flowmarc/ }).className).toContain("is-dim");
  });

  it("sends selected fact ids to the caller", async () => {
    const client = { ...createDemoClient(), graph: async () => graph } as BrainClient;
    const onOpenFact = vi.fn();
    render(<BrainClientContext.Provider value={client}><GraphMap onOpenFact={onOpenFact} /></BrainClientContext.Provider>);
    fireEvent.click(await screen.findByRole("button", { name: /^HuntOS, 2 facts/ }));
    fireEvent.click(await screen.findByRole("button", { name: /^Tech spec, 1 fact/ }));
    const panel = await screen.findByRole("complementary", { name: "Source details" });
    fireEvent.click(within(panel).getByRole("button", { name: /Primary: lead scoring/ }));
    expect(onOpenFact).toHaveBeenCalledWith("s1-m0");
  });

  it("uses the same demo knowledge records in the graph and Brain list", async () => {
    const demo = createDemoClient();
    const knowledge = await demo.knowledge();
    const graph = await demo.graph();
    const graphFacts = graph.documents.flatMap(document => document.memories);
    expect(graphFacts.map(fact => fact.id).sort()).toEqual(knowledge.map(item => item.id).sort());
    for (const fact of graphFacts) {
      expect((await demo.knowledgeRecord(fact.id)).statement).toBe(fact.memory);
    }

    const history = await demo.knowledge("", { include_superseded: true });
    const historyGraph = await demo.graph(true);
    const historyFacts = historyGraph.documents.flatMap(document => document.memories);
    expect(historyFacts.map(fact => fact.id).sort()).toEqual(history.map(item => item.id).sort());
    expect(historyFacts.some(fact => fact.valid_to && fact.superseded_by)).toBe(true);
  });
});
