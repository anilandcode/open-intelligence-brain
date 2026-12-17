import type { GraphDocument } from "./api";

export type TreeNode = {
  id: string;
  kind: "root" | "area" | "topic" | "source";
  label: string;
  children: TreeNode[];
  doc?: GraphDocument;
  facts: number;
};



const SEP = /\s+—\s+/;

/** "HUNT-OS-PRODUCT-UPGRADE-PLAN" → "Hunt os product upgrade plan"; leaves normal titles alone. */
export function prettyLabel(value: string): string {
  const spaced = value.replace(/(?<=[A-Za-z])[-_]+(?=[A-Za-z])/g, " ").trim();
  const letters = spaced.replace(/[^A-Za-z]/g, "");
  if (letters.length > 3 && letters === letters.toUpperCase()) {
    const lower = spaced.toLowerCase();
    return lower.charAt(0).toUpperCase() + lower.slice(1);
  }
  return spaced;
}

export function segments(title: string): string[] {
  return (title || "Untitled source").split(SEP).map((part) => part.trim()).filter(Boolean);
}

/** Group sources by the "Area — Topic — Title" convention their titles already use. */
export function buildTree(documents: GraphDocument[]): TreeNode {
  const areas = new Map<string, Map<string, GraphDocument[]>>();
  for (const doc of documents) {
    const parts = segments(doc.title);
    const area = parts.length > 1 ? parts[0] : "Other";
    const topic = parts.length > 2 ? parts[1] : parts.length === 2 ? parts[1] : parts[0];
    const topics = areas.get(area) ?? new Map<string, GraphDocument[]>();
    topics.set(topic, [...(topics.get(topic) ?? []), doc]);
    areas.set(area, topics);
  }
  const sourceNode = (doc: GraphDocument, topic?: string): TreeNode => {
    const parts = segments(doc.title);
    const rest = parts.length > 2 ? parts.slice(2) : parts.slice(-1);
    const kept = rest.filter((part, i) => !(i === 0 && topic && part === topic && rest.length > 1));
    const label = prettyLabel(kept[kept.length - 1] ?? doc.title);
    return { id: doc.id, kind: "source", label, children: [], doc, facts: doc.memories.length };
  };
  const areaNodes: TreeNode[] = [...areas.entries()]
    .map(([area, topics]) => {
      const children: TreeNode[] = [...topics.entries()].map(([topic, docs]) => {
        if (docs.length === 1) return { ...sourceNode(docs[0]), label: prettyLabel(topic) };
        const sources = docs.map((doc) => sourceNode(doc, topic)).sort((a, b) => b.facts - a.facts);
        return { id: `topic:${area}:${topic}`, kind: "topic", label: topic, children: sources, facts: sources.reduce((n, s) => n + s.facts, 0) };
      });
      children.sort((a, b) => (a.kind === b.kind ? b.facts - a.facts : a.kind === "topic" ? -1 : 1));
      return { id: `area:${area}`, kind: "area" as const, label: area, children, facts: children.reduce((n, c) => n + c.facts, 0) };
    })
    .sort((a, b) => (a.label === "Other" ? 1 : b.label === "Other" ? -1 : b.facts - a.facts));
  return { id: "root", kind: "root", label: "Your Brain", children: areaNodes, facts: areaNodes.reduce((n, a) => n + a.facts, 0) };
}

export function matches(doc: GraphDocument, needle: string): boolean {
  if (!needle) return true;
  const hay = `${doc.title} ${doc.summary} ${doc.memories.map((m) => m.memory).join(" ")}`.toLowerCase();
  return hay.includes(needle);
}

export function treeHit(node: TreeNode, needle: string): boolean {
  if (!needle) return true;
  if (node.doc) return matches(node.doc, needle);
  return node.children.some((child) => treeHit(child, needle));
}
