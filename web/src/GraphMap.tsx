import { PointerEvent as ReactPointerEvent, WheelEvent as ReactWheelEvent, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ChevronRight, Maximize2, Network, Search, X } from "lucide-react";
import type { Graph, GraphMemory } from "./api";
import { buildTree, matches, prettyLabel, segments, treeHit, type TreeNode } from "./graphTree";
import { useBrainClient } from "./client";
import { EmptyState, LoadingState } from "./LivePages";
import { plainText } from "./text";
import "./graph-map.css";

type Placed = { node: TreeNode; x: number; y: number; parent?: Placed; depth: number };

const COLUMN = { root: 0, area: 160, topic: 370, source: 580 } as const;
const SOURCE_WIDTH = 230;
const ROW = 36;
const NODE_WIDTH = 170;
const ROOT_WIDTH = 120;

function layout(root: TreeNode, expanded: Set<string>): Placed[] {
  const placed: Placed[] = [];
  let row = 0;
  const visit = (node: TreeNode, depth: number, parent?: Placed): Placed => {
    const x = node.kind === "source" && parent?.node.kind === "area" ? COLUMN.topic : COLUMN[node.kind];
    const item: Placed = { node, x, y: 0, parent, depth };
    placed.push(item);
    const open = node.kind === "root" || expanded.has(node.id);
    const kids = open ? node.children : [];
    if (!kids.length) {
      item.y = row * ROW;
      row += 1;
    } else {
      const placedKids = kids.map((child) => visit(child, depth + 1, item));
      item.y = (placedKids[0].y + placedKids[placedKids.length - 1].y) / 2;
    }
    return item;
  };
  visit(root, 0);
  return placed;
}

export function GraphMap({ onOpenFact }: { onOpenFact: (id: string) => void }) {
  const client = useBrainClient();
  const [data, setData] = useState<Graph | null>(null);
  const [failed, setFailed] = useState(false);
  const [showReplaced, setShowReplaced] = useState(false);
  const [query, setQuery] = useState("");
  const [expandedState, setExpanded] = useState<Set<string> | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [view, setView] = useState({ x: 24, y: 24, k: 1 });
  const canvas = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);
  const fitted = useRef(false);

  useEffect(() => {
    let cancelled = false;
    client.graph(showReplaced).then((graph) => { if (!cancelled) setData(graph); }).catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
  }, [client, showReplaced]);

  const tree = useMemo(() => buildTree(data?.documents ?? []), [data]);
  const expanded = useMemo(() => expandedState ?? new Set(tree.children.map((area) => area.id)), [expandedState, tree]);

  const needle = query.trim().toLowerCase();
  const openSet = useMemo(() => {
    if (!needle) return expanded;
    const next = new Set(expanded);
    for (const area of tree.children) {
      for (const child of area.children) {
        const hits = child.kind === "topic" ? child.children.some((s) => s.doc && matches(s.doc, needle)) : Boolean(child.doc && matches(child.doc, needle));
        if (hits) { next.add(area.id); if (child.kind === "topic") next.add(child.id); }
      }
    }
    return next;
  }, [expanded, needle, tree]);

  const placed = useMemo(() => layout(tree, openSet), [tree, openSet]);
  const bounds = useMemo(() => {
    const ys = placed.map((p) => p.y);
    const xs = placed.map((p) => p.x);
    return { width: Math.max(...xs, 0) + SOURCE_WIDTH + 40, height: Math.max(...ys, 0) + ROW, minY: Math.min(...ys, 0) };
  }, [placed]);

  const isHit = useCallback((node: TreeNode) => treeHit(node, needle), [needle]);
  const hitCount = useMemo(() => (needle ? (data?.documents ?? []).filter((d) => matches(d, needle)).length : 0), [data, needle]);

  const fit = useCallback(() => {
    const el = canvas.current;
    if (!el) return;
    const pad = 32;
    const k = Math.min(1.1, Math.max(0.3, Math.min((el.clientWidth - pad * 2) / bounds.width, (el.clientHeight - pad * 2) / (bounds.height || 1))));
    setView({ k, x: Math.max(pad, (el.clientWidth - bounds.width * k) / 2), y: (el.clientHeight - (bounds.height - bounds.minY) * k) / 2 - bounds.minY * k });
  }, [bounds]);

  useLayoutEffect(() => {
    if (!data || fitted.current || !placed.length) return;
    fitted.current = true;
    fit();
  }, [data, placed, fit]);

  const toggle = (id: string) => setExpanded(() => {
    const next = new Set(expanded);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest("button")) return;
    drag.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (d) setView((v) => ({ ...v, x: d.vx + e.clientX - d.x, y: d.vy + e.clientY - d.y }));
  };
  const onWheel = (e: ReactWheelEvent<HTMLDivElement>) => {
    const el = canvas.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const px = e.clientX - rect.left, py = e.clientY - rect.top;
    setView((v) => {
      const k = Math.min(2, Math.max(0.35, v.k * Math.exp(-e.deltaY * 0.0015)));
      return { k, x: px - ((px - v.x) * k) / v.k, y: py - ((py - v.y) * k) / v.k };
    });
  };

  if (failed) return <EmptyState icon={<Network />} title="Graph unavailable">Loading failed. Retry from the header. No sample graph has replaced your workspace.</EmptyState>;
  if (!data) return <LoadingState />;
  if (!data.documents.length) return <EmptyState icon={<Network />} title="Nothing to map yet">Approve knowledge and it appears here, grouped under its source.</EmptyState>;

  const selected = data.documents.find((doc) => doc.id === selectedId) ?? null;
  const selectedPath = selected ? segments(selected.title) : [];

  return (
    <div className="graph-map">
      <div className="graph-map-toolbar">
        <label className="graph-map-search">
          <Search size={16} aria-hidden="true" />
          <span className="sr-only">Search the graph</span>
          <input type="search" placeholder="Find a source or fact…" value={query} onChange={(e) => setQuery(e.target.value)} />
        </label>
        {needle && <span className="graph-map-count">{hitCount} {hitCount === 1 ? "source matches" : "sources match"}</span>}
        <label className="graph-map-toggle">
          <input type="checkbox" checked={showReplaced} onChange={(e) => setShowReplaced(e.target.checked)} />
          <span>Show replaced facts</span>
        </label>
        <button type="button" className="graph-map-fit" onClick={fit} aria-label="Fit graph to screen"><Maximize2 size={15} aria-hidden="true" />Fit</button>
      </div>
      <div className="graph-map-body">
        <div ref={canvas} className="graph-map-canvas" onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={() => (drag.current = null)} onPointerCancel={() => (drag.current = null)} onWheel={onWheel}>
          <div className="graph-map-inner" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})` }}>
            <svg className="graph-map-links" width={bounds.width} height={bounds.height - bounds.minY + ROW} style={{ top: bounds.minY }} aria-hidden="true">
              {placed.filter((p) => p.parent).map((p) => {
                const from = p.parent!;
                const x1 = from.x + (from.node.kind === "root" ? ROOT_WIDTH : NODE_WIDTH), y1 = from.y - bounds.minY + ROW / 2;
                const x2 = p.x, y2 = p.y - bounds.minY + ROW / 2;
                const mid = (x1 + x2) / 2;
                return <path key={p.node.id} d={`M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`} className={isHit(p.node) ? "" : "is-dim"} />;
              })}
            </svg>
            {placed.map((p) => {
              const { node } = p;
              const branch = node.kind === "area" || node.kind === "topic";
              const open = openSet.has(node.id);
              const dim = !isHit(node);
              return (
                <button
                  key={node.id}
                  type="button"
                  className={`graph-map-node is-${node.kind}${dim ? " is-dim" : ""}${node.id === selectedId ? " is-selected" : ""}`}
                  style={{ left: p.x, top: p.y }}
                  title={node.doc ? plainText(node.doc.title) : node.label}
                  aria-expanded={branch ? open : undefined}
                  aria-label={node.kind === "source" ? `${node.label}, ${node.facts} ${node.facts === 1 ? "fact" : "facts"}` : `${node.label}, ${node.facts} ${node.facts === 1 ? "fact" : "facts"}${branch ? (open ? ", expanded" : ", collapsed") : ""}`}
                  onClick={() => {
                    if (branch) toggle(node.id);
                    else if (node.kind === "source") setSelectedId(node.id === selectedId ? null : node.id);
                  }}
                >
                  {branch && <ChevronRight size={13} aria-hidden="true" className={open ? "is-open" : ""} />}
                  <span className="graph-map-label">{node.label}</span>
                  {node.kind !== "root" && <span className="graph-map-facts">{node.facts}</span>}
                </button>
              );
            })}
          </div>
          <p className="graph-map-hint">Drag to move · scroll to zoom · click a source to see its facts</p>
        </div>
        {selected && (
          <aside className="graph-map-panel" aria-label="Source details">
            <header>
              <div>
                <small>{selectedPath.length > 1 ? selectedPath.slice(0, -1).join(" / ") : "Source"}</small>
                <h2>{prettyLabel(selectedPath[selectedPath.length - 1] ?? selected.title)}</h2>
              </div>
              <button type="button" className="ghost-icon" aria-label="Close source details" onClick={() => setSelectedId(null)}><X size={18} /></button>
            </header>
            {selected.summary && <p className="graph-map-summary">{plainText(selected.summary)}</p>}
            <h3>What it taught the Brain <span>{selected.memories.length}</span></h3>
            <ul>
              {selected.memories.map((memory: GraphMemory) => {
                const m = memory as GraphMemory & { supersededBy?: string | null; validTo?: string | null };
                const replaced = Boolean(m.supersededBy || m.validTo || m.superseded_by || m.valid_to);
                return (
                  <li key={memory.id}>
                    <button type="button" onClick={() => onOpenFact(memory.id)}>
                      <span>{plainText(memory.memory)}</span>
                      {replaced && <em>Replaced</em>}
                      <ChevronRight size={14} aria-hidden="true" />
                    </button>
                  </li>
                );
              })}
            </ul>
          </aside>
        )}
      </div>
    </div>
  );
}
