import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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

function testClient(value: Graph = graph) {
  const graphCall = vi.fn(() => Promise.resolve(value));
  return {
    client: { ...createDemoClient(), graph: graphCall } as BrainClient,
    graphCall,
  };
}

function renderGraph(
  client: BrainClient,
  onOpenFact = vi.fn(),
  onOpenSource = vi.fn(),
  initialMode: "map" | "outline" | null = "map",
) {
  if (initialMode) window.sessionStorage.setItem("ob-graph-mode", initialMode);
  else window.sessionStorage.removeItem("ob-graph-mode");
  return render(
    <BrainClientContext.Provider value={client}>
      <GraphMap onOpenFact={onOpenFact} onOpenSource={onOpenSource} />
    </BrainClientContext.Provider>,
  );
}

function rect(left: number, top: number, width: number, height: number): DOMRect {
  return {
    x: left,
    y: top,
    top,
    right: left + width,
    bottom: top + height,
    left,
    width,
    height,
    toJSON: () => ({}),
  } as DOMRect;
}

function stubCanvasViewport(canvas: HTMLElement, width: number, height: number) {
  Object.defineProperties(canvas, {
    clientWidth: { configurable: true, value: width },
    clientHeight: { configurable: true, value: height },
  });
  vi.spyOn(canvas, "getBoundingClientRect").mockReturnValue(rect(0, 0, width, height));
}

function stubSourcePanelRect(panelRect: DOMRect) {
  const getBoundingClientRect = HTMLElement.prototype.getBoundingClientRect;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("ob-graph-source-panel") ? panelRect : getBoundingClientRect.call(this);
  });
}

async function prepareSourcePanTest(sourceRect: DOMRect, panelRect: DOMRect, narrow = false) {
  if (narrow) {
    vi.stubGlobal("matchMedia", vi.fn(() => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })));
  }
  const { client } = testClient();
  renderGraph(client, vi.fn(), vi.fn(), "map");
  const branch = await screen.findByRole("button", { name: /^HuntOS/ });
  const canvas = document.querySelector<HTMLElement>(".ob-graph-canvas");
  expect(canvas).not.toBeNull();
  stubCanvasViewport(canvas!, narrow ? 390 : 1200, 800);
  const world = canvas!.querySelector<HTMLElement>(".ob-graph-world")!;
  fireEvent.click(branch);
  const before = world.style.transform;
  const source = await screen.findByRole("button", { name: /^Tech spec/ });
  vi.spyOn(source, "getBoundingClientRect").mockReturnValue(sourceRect);
  stubSourcePanelRect(panelRect);
  return { world, before, source };
}

beforeEach(() => {
  window.sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
});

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
    const { client } = testClient();
    renderGraph(client);
    const topic = await screen.findByRole("button", { name: /^HuntOS, 2 facts, collapsed/ });
    expect(screen.queryByRole("button", { name: /^Tech spec/ })).toBeNull();
    expect(screen.queryByText(/lead scoring/)).toBeNull();
    fireEvent.click(topic);
    fireEvent.click(await screen.findByRole("button", { name: /^Tech spec, 1 fact/ }));
    const panel = await screen.findByRole("dialog", { name: "Tech spec" });
    expect(panel.textContent).toContain("Primary: lead scoring");
    expect(panel.textContent).not.toContain("**");
    expect(within(panel).getByText("1 approved fact")).toBeInTheDocument();
  });

  it("marks live camelCase superseded memories as replaced", async () => {
    const replacedGraph: Graph = {
      ...graph,
      documents: graph.documents.map((document) => document.id === "s1"
        ? { ...document, memories: [{ ...document.memories[0], supersededBy: "s2-m0" }] }
        : document),
    };
    const { client } = testClient(replacedGraph);
    renderGraph(client);
    fireEvent.click(await screen.findByRole("button", { name: /^HuntOS, 2 facts/ }));
    fireEvent.click(await screen.findByRole("button", { name: /^Tech spec, 1 fact/ }));

    const panel = await screen.findByRole("dialog", { name: "Tech spec" });
    expect(within(panel).getByText("Replaced")).toBeInTheDocument();
  });

  it("dims sources that do not match the search", async () => {
    const { client } = testClient();
    renderGraph(client);
    await screen.findByRole("button", { name: /^HuntOS/ });
    fireEvent.change(screen.getByRole("searchbox", { name: "Find a source or fact" }), { target: { value: "metro" } });
    await waitFor(() => expect(screen.getByText("1 source match")).toBeTruthy());
    expect(screen.getByRole("button", { name: /^Vision/ }).className).not.toContain("is-dim");
    expect(screen.getByRole("button", { name: /^Flowmarc/ }).className).toContain("is-dim");
  });

  it("sends selected fact and source ids to their callers", async () => {
    const { client } = testClient();
    const onOpenFact = vi.fn();
    const onOpenSource = vi.fn();
    renderGraph(client, onOpenFact, onOpenSource);
    fireEvent.click(await screen.findByRole("button", { name: /^HuntOS, 2 facts/ }));
    fireEvent.click(await screen.findByRole("button", { name: /^Tech spec, 1 fact/ }));
    const panel = await screen.findByRole("dialog", { name: "Tech spec" });
    fireEvent.click(within(panel).getByRole("button", { name: "Primary: lead scoring" }));
    expect(onOpenFact).toHaveBeenCalledWith("s1-m0");
    fireEvent.click(within(panel).getByRole("button", { name: "Open source: Projects — HuntOS — TECH_SPEC" }));
    expect(onOpenSource).toHaveBeenCalledWith("s1");
  });

  it("closes the source dialog on Escape and restores focus to its source pill", async () => {
    const { client } = testClient();
    renderGraph(client);
    fireEvent.click(await screen.findByRole("button", { name: /^HuntOS, 2 facts/ }));
    const source = await screen.findByRole("button", { name: /^Tech spec, 1 fact/ });
    fireEvent.click(source);
    await screen.findByRole("dialog", { name: "Tech spec" });
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Tech spec" })).not.toBeInTheDocument());
    expect(source).toHaveFocus();
  });

  it("does not handle Escape from another open native dialog", async () => {
    const { client } = testClient();
    renderGraph(client);
    fireEvent.click(await screen.findByRole("button", { name: /^HuntOS, 2 facts/ }));
    fireEvent.click(await screen.findByRole("button", { name: /^Tech spec, 1 fact/ }));
    const panel = await screen.findByRole("dialog", { name: "Tech spec" });

    const nativeDialog = document.createElement("dialog");
    nativeDialog.setAttribute("open", "");
    const child = document.createElement("button");
    nativeDialog.append(child);
    document.body.append(nativeDialog);
    const escape = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    child.dispatchEvent(escape);

    expect(escape.defaultPrevented).toBe(false);
    expect(panel).toBeInTheDocument();
    nativeDialog.remove();
  });

  it("switches Map and Outline tabs with click and keyboard navigation", async () => {
    const { client } = testClient();
    renderGraph(client);
    const map = screen.getByRole("tab", { name: "Map" });
    const outline = screen.getByRole("tab", { name: "Outline" });
    expect(map).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(map, { key: "ArrowRight" });
    expect(outline).toHaveAttribute("aria-selected", "true");
    expect(outline).toHaveFocus();
    await screen.findByRole("tree");
    fireEvent.keyDown(outline, { key: "Home" });
    expect(map).toHaveAttribute("aria-selected", "true");
    expect(map).toHaveFocus();
    fireEvent.click(outline);
    expect(outline).toHaveAttribute("aria-selected", "true");
  });

  it("defaults to Outline when the narrow media query matches", async () => {
    vi.stubGlobal("matchMedia", vi.fn(() => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })));
    const { client } = testClient();
    renderGraph(client, vi.fn(), vi.fn(), null);
    expect(screen.getByRole("tab", { name: "Outline" })).toHaveAttribute("aria-selected", "true");
    await screen.findByRole("tree");
  });

  it("supports Outline tree navigation and source selection keys", async () => {
    const { client } = testClient();
    renderGraph(client, vi.fn(), vi.fn(), "outline");
    const tree = await screen.findByRole("tree");
    const root = within(tree).getByRole("treeitem", { name: /^Personal Brain/ });
    fireEvent.keyDown(root, { key: "ArrowDown" });
    const area = within(tree).getByRole("treeitem", { name: /^Projects/ });
    expect(area).toHaveFocus();
    fireEvent.keyDown(area, { key: "ArrowRight" });
    const topic = within(tree).getByRole("treeitem", { name: /^HuntOS/ });
    expect(topic).toHaveFocus();
    fireEvent.keyDown(topic, { key: "ArrowLeft" });
    expect(area).toHaveFocus();
    fireEvent.keyDown(area, { key: "ArrowRight" });
    fireEvent.keyDown(topic, { key: "Enter" });
    expect(topic).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(topic, { key: "ArrowRight" });
    const source = within(tree).getByRole("treeitem", { name: /^Tech spec/ });
    expect(source).toHaveFocus();
    fireEvent.keyDown(source, { key: "Enter" });
    const panel = await screen.findByRole("dialog", { name: "Tech spec" });
    expect(within(panel).getByText("1 approved fact")).toBeInTheDocument();
  });

  it("keeps search focused when typing after selecting a source in Outline", async () => {
    const pilotGraph: Graph = {
      ...graph,
      documents: graph.documents.map((document) => {
        if (document.id === "s1") return { ...document, title: "Projects — Pilot — PILOT_BRIEF" };
        if (document.id === "s2") return { ...document, title: "Projects — Pilot — PILOT_TEST" };
        return document;
      }),
    };
    const { client } = testClient(pilotGraph);
    renderGraph(client, vi.fn(), vi.fn(), "outline");
    const tree = await screen.findByRole("tree");
    const root = within(tree).getByRole("treeitem", { name: /^Personal Brain/ });
    fireEvent.keyDown(root, { key: "ArrowDown" });
    const area = within(tree).getByRole("treeitem", { name: /^Projects/ });
    fireEvent.keyDown(area, { key: "ArrowRight" });
    const topic = within(tree).getByRole("treeitem", { name: /^Pilot/ });
    fireEvent.keyDown(topic, { key: "ArrowRight" });
    fireEvent.keyDown(topic, { key: "ArrowRight" });
    const source = within(tree).getByRole("treeitem", { name: /^Pilot brief/ });
    expect(source).toHaveFocus();
    fireEvent.keyDown(source, { key: "Enter" });
    await screen.findByRole("dialog", { name: "Pilot brief" });

    const search = screen.getByRole("searchbox", { name: "Find a source or fact" });
    search.focus();
    fireEvent.change(search, { target: { value: "pilot" } });

    expect(search).toHaveFocus();
    expect(search).toHaveValue("pilot");
  });

  it("changes the live zoom percentage with the zoom controls", async () => {
    const { client } = testClient();
    renderGraph(client);
    await screen.findByRole("button", { name: "Zoom in" });
    const percentage = screen.getByText("100%");
    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(percentage).toHaveTextContent("120%");
  });

  it("re-fits the map after a branch toggle and caps fit scale at 100%", async () => {
    const { client } = testClient();
    renderGraph(client);
    const canvas = await waitFor(() => {
      const element = document.querySelector(".ob-graph-canvas");
      expect(element).not.toBeNull();
      return element as HTMLElement;
    });
    const world = canvas.querySelector<HTMLElement>(".ob-graph-world")!;
    const before = world.style.transform;
    stubCanvasViewport(canvas, 760, 560);

    fireEvent.click(await screen.findByRole("button", { name: /^HuntOS/ }));

    await waitFor(() => expect(world.style.transform).not.toBe(before));
    const scale = Number(world.style.transform.match(/scale\(([^)]+)\)/)?.[1]);
    expect(scale).toBeGreaterThanOrEqual(0.35);
    expect(scale).toBeLessThanOrEqual(1);
  });

  it("fits within the free width when the source panel is open", async () => {
    const { client } = testClient();
    renderGraph(client);
    const canvas = await waitFor(() => {
      const element = document.querySelector(".ob-graph-canvas");
      expect(element).not.toBeNull();
      return element as HTMLElement;
    });
    stubCanvasViewport(canvas, 1200, 1000);
    fireEvent.click(await screen.findByRole("button", { name: /^HuntOS/ }));
    fireEvent.click(screen.getByRole("button", { name: "Fit graph to screen" }));
    const fullWidthFit = Number(screen.getByText(/^\d+%$/).textContent?.replace("%", ""));

    fireEvent.click(await screen.findByRole("button", { name: /^Tech spec/ }));
    const panel = await screen.findByRole("dialog", { name: "Tech spec" });
    vi.spyOn(panel, "getBoundingClientRect").mockReturnValue(rect(720, 650, 400, 300));
    fireEvent.click(screen.getByRole("button", { name: "Fit graph to screen" }));

    const panelInsetFit = Number(screen.getByText(/^\d+%$/).textContent?.replace("%", ""));
    expect(panelInsetFit).toBeLessThan(fullWidthFit);
  });

  it("does not pan a selected source when it does not intersect the panel", async () => {
    const { world, before, source } = await prepareSourcePanTest(
      rect(780, 256, 240, 40),
      rect(1000, 390, 400, 300),
    );

    fireEvent.click(source);
    await screen.findByRole("dialog", { name: "Tech spec" });

    expect(world.style.transform).toBe(before);
  });

  it("pans a selected source left by only its overlap with the desktop panel", async () => {
    const { world, before, source } = await prepareSourcePanTest(
      rect(780, 260, 240, 40),
      rect(800, 250, 400, 300),
    );

    fireEvent.click(source);
    await screen.findByRole("dialog", { name: "Tech spec" });

    const beforeTranslation = before.match(/translate\(([-\d.]+)px, ([-\d.]+)px\)/)!;
    const afterTranslation = world.style.transform.match(/translate\(([-\d.]+)px, ([-\d.]+)px\)/)!;
    expect(Number(afterTranslation[1])).toBeCloseTo(Number(beforeTranslation[1]) - 220);
    expect(Number(afterTranslation[2])).toBeCloseTo(Number(beforeTranslation[2]));
  });

  it("pans a selected source up by only its overlap with the mobile sheet", async () => {
    const { world, before, source } = await prepareSourcePanTest(
      rect(80, 340, 220, 40),
      rect(0, 360, 390, 300),
      true,
    );

    fireEvent.click(source);
    await screen.findByRole("dialog", { name: "Tech spec" });

    const beforeTranslation = before.match(/translate\(([-\d.]+)px, ([-\d.]+)px\)/)!;
    const afterTranslation = world.style.transform.match(/translate\(([-\d.]+)px, ([-\d.]+)px\)/)!;
    expect(Number(afterTranslation[1])).toBeCloseTo(Number(beforeTranslation[1]));
    expect(Number(afterTranslation[2])).toBeCloseTo(Number(beforeTranslation[2]) - 20);
  });

  it("refetches replaced facts when the Filters popover checkbox is enabled", async () => {
    const { client, graphCall } = testClient();
    renderGraph(client);
    await waitFor(() => expect(graphCall).toHaveBeenCalledWith(false));
    const filterButton = screen.getByRole("button", { name: "Filters" });
    fireEvent.click(filterButton);
    expect(filterButton).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(screen.getByRole("checkbox", { name: "Show replaced facts" }));
    await waitFor(() => expect(graphCall).toHaveBeenCalledWith(true));
  });

  it("uses the same demo knowledge records in the graph and Brain list", async () => {
    const demo = createDemoClient();
    const knowledge = await demo.knowledge();
    const graphData = await demo.graph();
    const graphFacts = graphData.documents.flatMap(document => document.memories);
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
