import { describe, expect, it } from "vitest";
import type { GraphDocument } from "./api";
import { buildTree } from "./graphTree";
import { defaultOpenBranches, layoutTree, matchingOpenBranches } from "./graphLayout";

const document = (id: string, title: string, memory: string): GraphDocument => ({
  id,
  title,
  summary: `${title} summary`,
  documentType: "note",
  createdAt: "",
  updatedAt: "",
  memories: [{ id: `${id}-fact`, memory, content: null, version: 1, memoryRelations: {} }],
});

const topicTree = () => buildTree([
  document("p1", "Projects — Pilot — Pilot brief", "A pilot starts with a guided setup."),
  document("p2", "Projects — Pilot — Kickoff notes", "Write a short kickoff summary."),
  document("p3", "Projects — Website", "Publish the product website."),
  document("r1", "Resources — Research plan", "Interview the customer team."),
]);

describe("graph layout", () => {
  it("alternates sorted areas right and left with mirrored columns", () => {
    const tree = buildTree([
      document("first", "Alpha — First source", "First"),
      document("second", "Bravo — Second source", "Second"),
      document("third", "Charlie — Third source", "Third"),
    ]);
    const { nodes } = layoutTree(tree, new Set(tree.children.map((area) => area.id)));
    const areas = tree.children.map((area) => nodes.find((placed) => placed.node.id === area.id)!);

    expect(nodes[0].x).toBe(0);
    expect(areas.map((area) => Math.sign(area.x))).toEqual([1, -1, 1]);
    expect(Math.abs(areas[0].x)).toBe(Math.abs(areas[1].x));
  });

  it("opens only the first area by default and keeps topics collapsed", () => {
    const tree = topicTree();
    const open = defaultOpenBranches(tree);
    const { nodes } = layoutTree(tree, open);

    expect([...open]).toEqual([tree.children[0].id]);
    expect(nodes.some((placed) => placed.node.kind === "topic")).toBe(true);
    expect(nodes.some((placed) => placed.node.id === "p1")).toBe(false);
    expect(nodes.some((placed) => placed.node.id === tree.children[1].children[0].id)).toBe(false);
  });

  it("opens matching area and topic branches for search", () => {
    const tree = topicTree();
    const open = matchingOpenBranches(tree, new Set(), "guided setup");
    const projectArea = tree.children.find((area) => area.label === "Projects")!;
    const pilotTopic = projectArea.children.find((child) => child.kind === "topic")!;
    const { nodes } = layoutTree(tree, open);

    expect(open.has(projectArea.id)).toBe(true);
    expect(open.has(pilotTopic.id)).toBe(true);
    expect(nodes.some((placed) => placed.node.id === "p1")).toBe(true);
  });

  it("does not place children of collapsed branches", () => {
    const tree = topicTree();
    const projectArea = tree.children.find((area) => area.label === "Projects")!;
    const pilotTopic = projectArea.children.find((child) => child.kind === "topic")!;
    const { nodes } = layoutTree(tree, new Set([projectArea.id]));

    expect(nodes.some((placed) => placed.node.id === pilotTopic.id)).toBe(true);
    expect(nodes.some((placed) => placed.node.id === "p1")).toBe(false);
    expect(nodes.some((placed) => placed.node.id === "p2")).toBe(false);
  });
});
