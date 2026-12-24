import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent, type WheelEvent as ReactWheelEvent } from "react";
import { ArrowUpRight, ChevronRight, FileText, Maximize, Minus, Network, Plus, Search, SlidersHorizontal, X } from "lucide-react";
import type { Graph, GraphMemory } from "./api";
import { buildTree, matches, prettyLabel, segments, treeHit, type TreeNode } from "./graphTree";
import { defaultOpenBranches, layoutTree, matchingOpenBranches, type GraphBounds, type Placed } from "./graphLayout";
import { useBrainClient } from "./client";
import { EmptyState, LoadingState } from "./LivePages";
import { BrandMark } from "./shell/BrandMark";
import { useMediaQuery } from "./shell/useMediaQuery";
import { plainText } from "./text";

type GraphMode = "map" | "outline";
type PanZoom = { x: number; y: number; k: number };
type OutlineEntry = { node: TreeNode; depth: number; parentId?: string };

function initialMode(isNarrow: boolean): GraphMode {
  try {
    const stored = sessionStorage.getItem("ob-graph-mode");
    if (stored === "map" || stored === "outline") return stored;
  } catch {
    return isNarrow ? "outline" : "map";
  }
  return isNarrow ? "outline" : "map";
}

function flattenOutline(root: TreeNode, open: ReadonlySet<string>): OutlineEntry[] {
  const entries: OutlineEntry[] = [{ node: root, depth: 0 }];
  const visit = (node: TreeNode, depth: number, parentId: string) => {
    entries.push({ node, depth, parentId });
    if (open.has(node.id)) node.children.forEach((child) => visit(child, depth + 1, node.id));
  };
  root.children.forEach((child) => visit(child, 1, root.id));
  return entries;
}

function displayLabel(node: TreeNode): string {
  return node.kind === "root" ? "Personal Brain" : prettyLabel(node.label);
}

function replacementMemory(memory: GraphMemory): boolean {
  return Boolean(memory.supersededBy ?? memory.superseded_by ?? memory.validTo ?? memory.valid_to);
}

export function GraphMap({ onOpenFact, onOpenSource }: {
  onOpenFact: (id: string) => void;
  onOpenSource: (id: string) => void;
}) {
  const client = useBrainClient();
  const isNarrow = useMediaQuery("(max-width: 880px)");
  const [mode, setMode] = useState<GraphMode>(() => initialMode(isNarrow));
  const [data, setData] = useState<Graph | null>(null);
  const [failed, setFailed] = useState(false);
  const [showReplaced, setShowReplaced] = useState(false);
  const [query, setQuery] = useState("");
  const [expandedState, setExpandedState] = useState<Set<string> | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [lastToggledId, setLastToggledId] = useState<string | null>(null);
  const [activeOutlineId, setActiveOutlineId] = useState("root");
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [view, setView] = useState<PanZoom>({ x: 0, y: 0, k: 1 });
  const canvas = useRef<HTMLDivElement>(null);
  const sourcePanel = useRef<HTMLElement | null>(null);
  const drag = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);
  const [direct, setDirect] = useState(false);
  const fitted = useRef(false);
  const fittedBounds = useRef<GraphBounds | null>(null);
  const modeTabs = useRef<Record<GraphMode, HTMLButtonElement | null>>({ map: null, outline: null });
  const filtersButton = useRef<HTMLButtonElement>(null);
  const filtersPopover = useRef<HTMLDivElement>(null);
  const mapNodeRefs = useRef(new Map<string, HTMLButtonElement>());
  const outlineNodeRefs = useRef(new Map<string, HTMLButtonElement>());
  const focusOutlineOnRender = useRef(false);
  const panelCloseButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    try {
      sessionStorage.setItem("ob-graph-mode", mode);
    } catch {
      return;
    }
  }, [mode]);

  useEffect(() => {
    let cancelled = false;
    client.graph(showReplaced)
      .then((graph) => {
        if (!cancelled) {
          setData(graph);
          setFailed(false);
          setSelectedId((current) => current && graph.documents.some((doc) => doc.id === current) ? current : null);
        }
      })
      .catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
  }, [client, showReplaced]);

  const tree = useMemo(() => buildTree(data?.documents ?? []), [data]);
  const defaultExpanded = useMemo(() => defaultOpenBranches(tree), [tree]);
  const expanded = expandedState ?? defaultExpanded;
  const needle = query.trim().toLowerCase();
  const openSet = useMemo(() => matchingOpenBranches(tree, expanded, needle), [tree, expanded, needle]);
  const { nodes: placed, bounds } = useMemo(() => layoutTree(tree, openSet), [tree, openSet]);
  const outlineNodes = useMemo(() => flattenOutline(tree, openSet), [tree, openSet]);
  const outlineFocusId = outlineNodes.some((item) => item.node.id === activeOutlineId)
    ? activeOutlineId
    : outlineNodes[0]?.node.id ?? "root";
  const placedById = useMemo(() => new Map<string, Placed>(placed.map((item) => [item.node.id, item])), [placed]);
  const isHit = useCallback((node: TreeNode) => treeHit(node, needle), [needle]);
  const hitCount = useMemo(() => (needle ? (data?.documents ?? []).filter((doc) => matches(doc, needle)).length : 0), [data, needle]);
  const selected = data?.documents.find((doc) => doc.id === selectedId) ?? null;
  const selectedTitle = selected ? prettyLabel(segments(selected.title).at(-1) ?? selected.title) : "";
  const activePath = useMemo(() => {
    const ids = new Set<string>();
    let item = placedById.get(selectedId ?? lastToggledId ?? "");
    while (item?.parent) {
      ids.add(item.node.id);
      item = item.parent;
    }
    return ids;
  }, [placedById, selectedId, lastToggledId]);

  const fitViewport = useCallback(() => {
    const el = canvas.current;
    if (!el || !el.clientWidth || !el.clientHeight) return null;
    let width = el.clientWidth;
    let height = el.clientHeight;
    const panel = sourcePanel.current;
    if (panel) {
      const canvasRect = el.getBoundingClientRect();
      const panelRect = panel.getBoundingClientRect();
      if (panelRect.width && panelRect.height) {
        if (isNarrow) height = Math.min(height, Math.max(0, panelRect.top - canvasRect.top));
        else width = Math.min(width, Math.max(0, panelRect.left - canvasRect.left));
      }
    }
    return { width, height };
  }, [isNarrow]);

  const fit = useCallback(() => {
    const viewport = fitViewport();
    if (!viewport?.width || !viewport.height) return false;
    const padding = 44;
    const k = Math.max(0.35, Math.min(1, (viewport.width - padding * 2) / bounds.width, (viewport.height - padding * 2) / bounds.height));
    setDirect(false);
    setView({ k, x: (viewport.width - bounds.width * k) / 2, y: (viewport.height - bounds.height * k) / 2 });
    fitted.current = true;
    fittedBounds.current = bounds;
    return true;
  }, [bounds, fitViewport]);

  useLayoutEffect(() => {
    if (!data || mode !== "map") return;
    if (!fitted.current || fittedBounds.current !== bounds) fit();
  }, [bounds, data, fit, mode]);

  useLayoutEffect(() => {
    if (!selectedId) return;
    panelCloseButton.current?.focus();
  }, [selectedId]);

  const keepSelectedSourceInView = useCallback(() => {
    if (mode !== "map" || !selectedId) return;
    const el = canvas.current;
    const node = mapNodeRefs.current.get(selectedId);
    if (!el || !node) return;
    const canvasRect = el.getBoundingClientRect();
    if (!canvasRect.width || !canvasRect.height) return;
    const nodeRect = node.getBoundingClientRect();
    let x = nodeRect.left < canvasRect.left
      ? canvasRect.left - nodeRect.left
      : nodeRect.right > canvasRect.right ? canvasRect.right - nodeRect.right : 0;
    let y = nodeRect.top < canvasRect.top
      ? canvasRect.top - nodeRect.top
      : nodeRect.bottom > canvasRect.bottom ? canvasRect.bottom - nodeRect.bottom : 0;
    const panel = sourcePanel.current;
    if (panel) {
      const panelRect = panel.getBoundingClientRect();
      if (panelRect.width && panelRect.height) {
        const intersectsPanel = nodeRect.left < panelRect.right
          && nodeRect.right > panelRect.left
          && nodeRect.top < panelRect.bottom
          && nodeRect.bottom > panelRect.top;
        if (intersectsPanel) {
          if (isNarrow) y = Math.min(y, panelRect.top - nodeRect.bottom);
          else x = Math.min(x, panelRect.left - nodeRect.right);
        }
      }
    }
    if (x || y) {
      setDirect(false);
      setView((current) => ({ ...current, x: current.x + x, y: current.y + y }));
    }
  }, [isNarrow, mode, selectedId]);

  useLayoutEffect(() => {
    keepSelectedSourceInView();
  }, [keepSelectedSourceInView]);

  useLayoutEffect(() => {
    if (!focusOutlineOnRender.current || mode !== "outline") return;
    const target = outlineNodeRefs.current.get(activeOutlineId);
    if (target) {
      target.focus();
      focusOutlineOnRender.current = false;
    }
  }, [activeOutlineId, outlineNodes, mode]);

  const toggleBranch = useCallback((id: string) => {
    const wasOpen = openSet.has(id);
    setExpandedState((current) => {
      const next = new Set(current ?? defaultExpanded);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    setLastToggledId(wasOpen ? null : id);
  }, [defaultExpanded, openSet]);

  const focusGraphNode = useCallback((id: string) => {
    (outlineNodeRefs.current.get(id) ?? mapNodeRefs.current.get(id))?.focus();
  }, []);

  const closeSourcePanel = useCallback(() => {
    if (!selectedId) return;
    const id = selectedId;
    setSelectedId(null);
    focusGraphNode(id);
  }, [focusGraphNode, selectedId]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      const target = event.target as Element | null;
      const nativeDialog = target?.closest?.("dialog[open]");
      if (nativeDialog && !sourcePanel.current?.contains(nativeDialog)) return;
      if (filtersOpen) {
        event.preventDefault();
        setFiltersOpen(false);
        filtersButton.current?.focus();
      } else if (selectedId) {
        event.preventDefault();
        closeSourcePanel();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [closeSourcePanel, filtersOpen, selectedId]);

  useEffect(() => {
    if (!filtersOpen) return;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Node && !filtersPopover.current?.contains(target) && !filtersButton.current?.contains(target)) {
        setFiltersOpen(false);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [filtersOpen]);

  const zoomAt = useCallback((factor: number, point?: { x: number; y: number }) => {
    const el = canvas.current;
    if (!el) return;
    setDirect(Boolean(point));
    const x = point?.x ?? el.clientWidth / 2;
    const y = point?.y ?? el.clientHeight / 2;
    setView((current) => {
      const k = Math.min(2, Math.max(0.35, current.k * factor));
      return {
        k,
        x: x - ((x - current.x) * k) / current.k,
        y: y - ((y - current.y) * k) / current.k,
      };
    });
  }, []);

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if ((event.target as HTMLElement).closest?.("button, input, label")) return;
    setDirect(true);
    drag.current = { x: event.clientX, y: event.clientY, vx: view.x, vy: view.y };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const current = drag.current;
    if (current) setView((previous) => ({ ...previous, x: current.vx + event.clientX - current.x, y: current.vy + event.clientY - current.y }));
  };
  const onWheel = (event: ReactWheelEvent<HTMLDivElement>) => {
    const el = canvas.current;
    if (!el) return;
    event.preventDefault();
    const rect = el.getBoundingClientRect();
    zoomAt(Math.exp(-event.deltaY * 0.0015), { x: event.clientX - rect.left, y: event.clientY - rect.top });
  };

  const switchMode = (next: GraphMode) => {
    setMode(next);
    modeTabs.current[next]?.focus();
  };
  const onModeKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    let next: GraphMode | null = null;
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") next = mode === "map" ? "outline" : "map";
    else if (event.key === "Home") next = "map";
    else if (event.key === "End") next = "outline";
    if (!next) return;
    event.preventDefault();
    switchMode(next);
  };

  const setOutlineFocus = (id: string) => {
    setActiveOutlineId(id);
    const target = outlineNodeRefs.current.get(id);
    if (target) {
      focusOutlineOnRender.current = false;
      target.focus();
    } else {
      focusOutlineOnRender.current = true;
    }
  };
  const handleOutlineKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>, index: number, item: OutlineEntry) => {
    const node = item.node;
    const branch = node.kind === "root" || node.kind === "area" || node.kind === "topic";
    const canToggle = node.kind === "area" || node.kind === "topic";
    const open = node.kind === "root" || openSet.has(node.id);
    const children = node.kind === "root" ? tree.children : node.children;
    const move = (targetIndex: number) => {
      const target = outlineNodes[targetIndex];
      if (target) setOutlineFocus(target.node.id);
    };

    if (event.key === "ArrowDown") {
      event.preventDefault();
      move(Math.min(index + 1, outlineNodes.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      move(Math.max(index - 1, 0));
    } else if (event.key === "Home") {
      event.preventDefault();
      move(0);
    } else if (event.key === "End") {
      event.preventDefault();
      move(outlineNodes.length - 1);
    } else if (event.key === "ArrowRight" && branch && children.length) {
      event.preventDefault();
      if (canToggle && !open) toggleBranch(node.id);
      else {
        const child = outlineNodes[index + 1];
        if (child?.parentId === node.id) setOutlineFocus(child.node.id);
      }
    } else if (event.key === "ArrowLeft") {
      if (canToggle && open) {
        event.preventDefault();
        toggleBranch(node.id);
      } else if (item.parentId) {
        event.preventDefault();
        setOutlineFocus(item.parentId);
      }
    } else if (event.key === "Enter" || event.key === " " || event.key === "Spacebar") {
      event.preventDefault();
      if (canToggle) toggleBranch(node.id);
      else if (node.kind === "source") {
        setSelectedId((current) => current === node.id ? null : node.id);
      }
    }
  };

  const renderSourcePanel = () => {
    if (!selected) return null;
    const approvedCount = selected.memories.length;
    const memoryLabels = new Map((data?.documents ?? []).flatMap((doc) => doc.memories.map((memory) => [memory.id, memory.memory] as const)));
    return (
      <section ref={sourcePanel} className="ob-graph-source-panel" role="dialog" aria-labelledby="ob-graph-source-title">
        <header className="ob-graph-source-header">
          <FileText size={18} aria-hidden="true" />
          <h2 id="ob-graph-source-title">{selectedTitle}</h2>
          <button className="ob-graph-icon-button ob-graph-open-source" type="button" aria-label={`Open source: ${selected.title}`} onClick={() => onOpenSource(selected.id)}>
            <ArrowUpRight size={16} aria-hidden="true" />
          </button>
          <button ref={panelCloseButton} className="ob-graph-icon-button" type="button" aria-label="Close source panel" onClick={closeSourcePanel}>
            <X size={18} aria-hidden="true" />
          </button>
        </header>
        <p className="ob-graph-approved-kicker">{approvedCount} approved {approvedCount === 1 ? "fact" : "facts"}</p>
        <ul className="ob-graph-facts">
          {selected.memories.map((memory: GraphMemory) => (
            <li key={memory.id}>
              <button type="button" onClick={() => onOpenFact(memory.id)} aria-label={plainText(memory.memory)}>
                <span className="ob-graph-fact-content">
                  <span className="ob-graph-fact-text">{plainText(memory.memory)}</span>
                  <span className="ob-graph-fact-meta">
                    {memory.isInferred && <em>Inferred</em>}
                    {replacementMemory(memory) && <em>Replaced</em>}
                    {Object.entries(memory.memoryRelations).map(([targetId, relation]) => (
                      <small
                        key={`${targetId}-${relation}`}
                        className={`ob-graph-relation${relation === "sibling" || relation === "similar" ? " ob-graph-relation--light" : ""}`}
                      >
                        {relation === "extends" ? "Extends" : relation === "derives" ? "Derived from" : relation === "updates" ? "Updates" : relation === "sibling" ? "Sibling" : "Similar"}: {memoryLabels.get(targetId) ?? targetId}
                      </small>
                    ))}
                  </span>
                </span>
                <ChevronRight size={16} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      </section>
    );
  };

  return (
    <div className="ob-graph">
      <header className="ob-graph-toolbar">
        <h1 className="ob-graph-title">Graph</h1>
        <div className="ob-graph-tabs" role="tablist" aria-label="Graph view">
          <button
            ref={(button) => { modeTabs.current.map = button; }}
            id="ob-graph-tab-map"
            type="button"
            role="tab"
            aria-selected={mode === "map"}
            aria-controls="ob-graph-map-panel"
            tabIndex={mode === "map" ? 0 : -1}
            onClick={() => switchMode("map")}
            onKeyDown={onModeKeyDown}
          >Map</button>
          <button
            ref={(button) => { modeTabs.current.outline = button; }}
            id="ob-graph-tab-outline"
            type="button"
            role="tab"
            aria-selected={mode === "outline"}
            aria-controls="ob-graph-outline-panel"
            tabIndex={mode === "outline" ? 0 : -1}
            onClick={() => switchMode("outline")}
            onKeyDown={onModeKeyDown}
          >Outline</button>
        </div>
        <div className="ob-graph-toolbar-right">
          <label className="ob-graph-search">
            <Search size={16} aria-hidden="true" />
            <span className="ob-visually-hidden">Find a source or fact</span>
            <input
              type="search"
              placeholder="Find a source or fact"
              value={query}
              onFocus={() => { focusOutlineOnRender.current = false; }}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
          {needle && <span className="ob-graph-search-count" aria-live="polite">{hitCount} {hitCount === 1 ? "source match" : "sources match"}</span>}
          <div className="ob-graph-filters">
            <button
              ref={filtersButton}
              className="ob-graph-filter-button"
              type="button"
              aria-expanded={filtersOpen}
              aria-haspopup="dialog"
              aria-label="Filters"
              onClick={() => setFiltersOpen((open) => !open)}
            >
              <SlidersHorizontal size={16} aria-hidden="true" />
              <span>Filters</span>
            </button>
            {filtersOpen && (
              <div className="ob-graph-filter-popover" role="dialog" aria-label="Graph filters" ref={filtersPopover}>
              <label><input type="checkbox" checked={showReplaced} onChange={(event) => {
                setFailed(false);
                setSelectedId(null);
                setShowReplaced(event.target.checked);
              }} />Show replaced facts</label>
              </div>
            )}
          </div>
        </div>
      </header>

      <div className="ob-graph-workspace">
        {failed ? (
          <div id={mode === "map" ? "ob-graph-map-panel" : "ob-graph-outline-panel"} className="ob-graph-state-panel" role="tabpanel" aria-labelledby={mode === "map" ? "ob-graph-tab-map" : "ob-graph-tab-outline"}>
            <div className="ob-graph-state"><EmptyState icon={<Network />} title="Graph unavailable">Loading failed. Retry from the header. No sample graph has replaced your workspace.</EmptyState></div>
          </div>
        ) : !data ? (
          <div id={mode === "map" ? "ob-graph-map-panel" : "ob-graph-outline-panel"} className="ob-graph-state-panel" role="tabpanel" aria-labelledby={mode === "map" ? "ob-graph-tab-map" : "ob-graph-tab-outline"}>
            <div className="ob-graph-state"><LoadingState /></div>
          </div>
        ) : !data.documents.length ? (
          <div id={mode === "map" ? "ob-graph-map-panel" : "ob-graph-outline-panel"} className="ob-graph-state-panel" role="tabpanel" aria-labelledby={mode === "map" ? "ob-graph-tab-map" : "ob-graph-tab-outline"}>
            <div className="ob-graph-state"><EmptyState icon={<Network />} title="Nothing to map yet">Approve knowledge and it appears here, grouped under its source.</EmptyState></div>
          </div>
        ) : mode === "map" ? (
          <div id="ob-graph-map-panel" className="ob-graph-map" role="tabpanel" aria-labelledby="ob-graph-tab-map">
            <div
              ref={canvas}
              className="ob-graph-canvas"
              onPointerDown={onPointerDown}
              onPointerMove={onPointerMove}
              onPointerUp={() => { drag.current = null; }}
              onPointerCancel={() => { drag.current = null; }}
              onWheel={onWheel}
              style={{ backgroundPosition: `${view.x}px ${view.y}px` }}
            >
              <div className="ob-graph-world" style={{ transition: direct ? "none" : undefined, width: bounds.width, height: bounds.height, transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})` }}>
                <svg className="ob-graph-connectors" width={bounds.width} height={bounds.height} viewBox={`0 0 ${bounds.width} ${bounds.height}`} aria-hidden="true">
                  {placed.filter((item) => item.parent).map((item) => {
                    const parent = item.parent!;
                    const x1 = parent.x - bounds.minX + item.side * parent.width / 2;
                    const x2 = item.x - bounds.minX - item.side * item.width / 2;
                    const y1 = parent.y - bounds.minY;
                    const y2 = item.y - bounds.minY;
                    const control1 = x1 + item.side * 72;
                    const control2 = x2 - item.side * 72;
                    const hit = isHit(item.node);
                    return (
                      <path
                        key={item.node.id}
                        d={`M${x1},${y1} C${control1},${y1} ${control2},${y2} ${x2},${y2}`}
                        className={`${activePath.has(item.node.id) ? "is-active " : ""}${hit ? "" : "is-dim"}`}
                      />
                    );
                  })}
                </svg>
                {placed.map((item: Placed) => {
                  const { node } = item;
                  const x = item.x - bounds.minX;
                  const y = item.y - bounds.minY;
                  if (node.kind === "root") {
                    return (
                      <div key={node.id} className="ob-graph-root" style={{ left: x, top: y - 48 }} aria-label="Personal Brain">
                        <span className="ob-graph-root-mark"><BrandMark /></span>
                        <span className="ob-graph-root-title">Personal Brain</span>
                      </div>
                    );
                  }
                  const branch = node.kind === "area" || node.kind === "topic";
                  const open = openSet.has(node.id);
                  const hit = isHit(node);
                  const classes = [
                    "ob-graph-node",
                    `is-${node.kind}`,
                    open && branch ? "is-open" : "",
                    node.id === selectedId ? "is-selected" : "",
                    hit ? "" : "is-dim",
                  ].filter(Boolean).join(" ");
                  const style: CSSProperties = { left: x, top: y, width: item.width };
                  return (
                    <button
                      key={node.id}
                      ref={(button) => {
                        if (button) mapNodeRefs.current.set(node.id, button);
                        else mapNodeRefs.current.delete(node.id);
                      }}
                      type="button"
                      className={classes}
                      style={style}
                      title={node.doc ? plainText(node.doc.title) : node.label}
                      aria-expanded={branch ? open : undefined}
                      aria-pressed={node.kind === "source" ? node.id === selectedId : undefined}
                      aria-label={node.kind === "source" ? `${displayLabel(node)}, ${node.facts} ${node.facts === 1 ? "fact" : "facts"}` : `${displayLabel(node)}, ${node.facts} ${node.facts === 1 ? "fact" : "facts"}, ${open ? "expanded" : "collapsed"}`}
                      onClick={() => {
                        if (branch) toggleBranch(node.id);
                        else if (node.kind === "source") setSelectedId((current) => current === node.id ? null : node.id);
                      }}
                    >
                      {branch ? (open ? <Minus size={14} aria-hidden="true" /> : <Plus size={14} aria-hidden="true" />) : <FileText size={14} aria-hidden="true" />}
                      <span className="ob-graph-node-label">{displayLabel(node)}</span>
                      <span className="ob-graph-node-count">{node.facts}</span>
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="ob-graph-zoom" role="group" aria-label="Graph zoom controls">
              <button type="button" aria-label="Zoom out" onClick={() => zoomAt(1 / 1.2)}><Minus size={15} aria-hidden="true" /></button>
              <span aria-live="polite" aria-atomic="true">{Math.round(view.k * 100)}%</span>
              <button type="button" aria-label="Zoom in" onClick={() => zoomAt(1.2)}><Plus size={15} aria-hidden="true" /></button>
              <span className="ob-graph-zoom-divider" aria-hidden="true" />
              <button type="button" className="ob-graph-fit" aria-label="Fit graph to screen" onClick={fit}>
                <Maximize size={15} aria-hidden="true" /><span>Fit</span>
              </button>
            </div>
          </div>
        ) : (
          <div id="ob-graph-outline-panel" className="ob-graph-outline-panel" role="tabpanel" aria-labelledby="ob-graph-tab-outline">
            <div
              className="ob-graph-outline"
              role="tree"
              aria-label="Brain knowledge graph"
              onBlur={(event) => {
                const target = event.relatedTarget;
                if (!(target instanceof Node) || !event.currentTarget.contains(target)) {
                  focusOutlineOnRender.current = false;
                }
              }}
            >
              {outlineNodes.map((item, index) => {
                const { node } = item;
                const branch = node.kind === "root" || node.kind === "area" || node.kind === "topic";
                const open = node.kind === "root" || openSet.has(node.id);
                const hit = isHit(node);
                return (
                  <button
                    key={node.id}
                    ref={(button) => {
                      if (button) outlineNodeRefs.current.set(node.id, button);
                      else outlineNodeRefs.current.delete(node.id);
                    }}
                    type="button"
                    role="treeitem"
                    className={`ob-graph-outline-row is-${node.kind}${node.id === selectedId ? " is-selected" : ""}${hit ? "" : " is-dim"}`}
                    style={{ paddingInlineStart: `${12 + item.depth * 20}px` }}
                    aria-level={item.depth + 1}
                    aria-expanded={branch ? open : undefined}
                    aria-selected={node.kind === "source" ? node.id === selectedId : undefined}
                    tabIndex={outlineFocusId === node.id ? 0 : -1}
                    aria-label={`${displayLabel(node)}, ${node.facts} ${node.facts === 1 ? "fact" : "facts"}${branch ? `, ${open ? "expanded" : "collapsed"}` : ""}`}
                    onFocus={() => setActiveOutlineId(node.id)}
                    onClick={() => {
                      setOutlineFocus(node.id);
                      if (node.kind === "area" || node.kind === "topic") toggleBranch(node.id);
                      else if (node.kind === "source") setSelectedId((current) => current === node.id ? null : node.id);
                    }}
                    onKeyDown={(event) => handleOutlineKeyDown(event, index, item)}
                  >
                    {branch ? (open ? <Minus size={14} aria-hidden="true" /> : <Plus size={14} aria-hidden="true" />) : <FileText size={15} aria-hidden="true" />}
                    <span className="ob-graph-outline-label">{displayLabel(node)}</span>
                    <span className="ob-graph-outline-count">{node.facts}</span>
                  </button>
                );
              })}
            </div>
          </div>
        )}
        {renderSourcePanel()}
      </div>
    </div>
  );
}
