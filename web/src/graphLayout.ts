import { matches, type TreeNode } from "./graphTree";

export type Placed = {
  node: TreeNode;
  x: number;
  y: number;
  width: number;
  depth: number;
  side: -1 | 0 | 1;
  parent?: Placed;
};

export type GraphBounds = {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  width: number;
  height: number;
};

type Side = -1 | 1;
type Entry = { node: TreeNode; parentId?: string; depth: number; side: -1 | 0 | 1 };

const ROOT_WIDTH = 96;
const ROOT_LABEL_WIDTH = 180;
const COLUMN_GAP = 110;
const ROW_GAP = 64;
const MAX_PILL_WIDTH = 220;

function pillWidth(node: TreeNode): number {
  if (node.kind === "root") return ROOT_WIDTH;
  const minimum = node.kind === "source" ? 140 : 120;
  const iconAndCount = node.kind === "source" ? 56 : 52;
  const countWidth = String(node.facts).length * 8 + 8;
  return Math.min(MAX_PILL_WIDTH, Math.max(minimum, node.label.length * 8 + iconAndCount + countWidth));
}

export function defaultOpenBranches(root: TreeNode): Set<string> {
  const firstArea = root.children[0];
  return new Set(firstArea ? [firstArea.id] : []);
}

export function matchingOpenBranches(root: TreeNode, open: ReadonlySet<string>, needle: string): Set<string> {
  const normalized = needle.trim().toLowerCase();
  const next = new Set(open);
  if (!normalized) return next;

  for (const area of root.children) {
    const matchingChildren = area.children.filter((child) => child.kind === "topic"
      ? child.children.some((source) => source.doc && matches(source.doc, normalized))
      : Boolean(child.doc && matches(child.doc, normalized)));
    if (matchingChildren.length) {
      next.add(area.id);
      matchingChildren.forEach((child) => { if (child.kind === "topic") next.add(child.id); });
    }
  }
  return next;
}

export function layoutTree(root: TreeNode, open: ReadonlySet<string>): { nodes: Placed[]; bounds: GraphBounds } {
  const entries: Entry[] = [{ node: root, depth: 0, side: 0 }];
  const childrenById = new Map<string, TreeNode[]>();
  const leavesBySide: Record<Side, TreeNode[]> = { [-1]: [], [1]: [] };

  const visit = (node: TreeNode, parentId: string, depth: number, side: Side) => {
    entries.push({ node, parentId, depth, side });
    const children = open.has(node.id) ? node.children : [];
    childrenById.set(node.id, children);
    if (!children.length) {
      leavesBySide[side].push(node);
      return;
    }
    children.forEach((child) => visit(child, node.id, depth + 1, side));
  };

  root.children.forEach((area, index) => visit(area, root.id, 1, index % 2 === 0 ? 1 : -1));
  childrenById.set(root.id, root.children);

  const leafY = new Map<string, number>();
  ([-1, 1] as const).forEach((side) => {
    const leaves = leavesBySide[side];
    leaves.forEach((node, index) => leafY.set(node.id, (index - (leaves.length - 1) / 2) * ROW_GAP));
  });

  const leafYsFor = (node: TreeNode): number[] => {
    const children = childrenById.get(node.id) ?? [];
    if (!children.length) return [leafY.get(node.id) ?? 0];
    return children.flatMap(leafYsFor);
  };
  const yFor = (node: TreeNode): number => {
    if (node.kind === "root") return 0;
    const leafYs = leafYsFor(node);
    return leafYs.reduce((sum, y) => sum + y, 0) / leafYs.length;
  };

  const widthsByDepth = new Map<number, number>();
  entries.forEach(({ node, depth }) => widthsByDepth.set(depth, Math.max(widthsByDepth.get(depth) ?? 0, pillWidth(node))));
  const maxDepth = Math.max(...entries.map(({ depth }) => depth));
  const xByDepth = new Map<number, number>([[0, 0]]);
  for (let depth = 1; depth <= maxDepth; depth += 1) {
    const previousWidth = widthsByDepth.get(depth - 1) ?? ROOT_WIDTH;
    const width = widthsByDepth.get(depth) ?? MAX_PILL_WIDTH;
    xByDepth.set(depth, (xByDepth.get(depth - 1) ?? 0) + previousWidth / 2 + COLUMN_GAP + width / 2);
  }

  const byId = new Map<string, Placed>();
  const nodes = entries.map(({ node, parentId, depth, side }) => {
    const parent = parentId ? byId.get(parentId) : undefined;
    const placed: Placed = {
      node,
      x: side === 0 ? 0 : side * (xByDepth.get(depth) ?? 0),
      y: yFor(node),
      width: pillWidth(node),
      depth,
      side,
      parent,
    };
    byId.set(node.id, placed);
    return placed;
  });

  const minX = Math.min(...nodes.map((placed) => placed.x - (placed.node.kind === "root" ? ROOT_LABEL_WIDTH / 2 : placed.width / 2)));
  const maxX = Math.max(...nodes.map((placed) => placed.x + (placed.node.kind === "root" ? ROOT_LABEL_WIDTH / 2 : placed.width / 2)));
  const minY = Math.min(...nodes.map((placed) => placed.node.kind === "root" ? placed.y - 48 : placed.y - 22));
  const maxY = Math.max(...nodes.map((placed) => placed.node.kind === "root" ? placed.y + 128 : placed.y + 22));
  return { nodes, bounds: { minX, maxX, minY, maxY, width: maxX - minX, height: maxY - minY } };
}
