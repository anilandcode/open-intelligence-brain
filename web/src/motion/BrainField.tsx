import { useEffect, useRef } from "react";
import { assignRoles, readBrain, type BrainPoint } from "./brainPoints";
import { motionPaused, prefersReducedMotion } from "./preference";

const PAPER = "250, 250, 249";
const STOP = "#e8503c";
const ARRIVE_MS = 1100;

const clamp = (n: number) => Math.min(1, Math.max(0, n));
const ease = (n: number) => n * n * (3 - 2 * n);

/**
 * The brain drawn from the workspace itself: a bright square is an approved
 * fact, a red one is a proposal held for a person. Decorative to assistive
 * technology, because the same numbers are written beside it.
 */
export function BrainField({ approved, held, className = "" }: { approved: number; held: number; className?: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const counts = useRef({ approved, held });
  const redraw = useRef<() => void>(() => undefined);

  useEffect(() => {
    counts.current = { approved, held };
    redraw.current();
  }, [approved, held]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext?.("2d");
    if (!canvas || !ctx) return;
    const still = prefersReducedMotion();
    const pointer = { x: 0, y: 0, tx: 0, ty: 0 };
    let points: BrainPoint[] = [];
    let roles = assignRoles(0, 0, 0);
    let width = 0;
    let height = 0;
    let frame = 0;
    let visible = true;
    let last = 0;
    let clock = 0;
    let arrived = still ? ARRIVE_MS : 0;

    const paint = () => {
      ctx.clearRect(0, 0, width, height);
      const turn = still ? 0 : Math.sin(clock * 0.32) * 0.28 + pointer.x * 0.3;
      const tilt = still ? 0 : Math.sin(clock * 0.23) * 0.06 + pointer.y * 0.16;
      const cos = Math.cos(turn);
      const sin = Math.sin(turn);
      const scale = Math.min(width * 0.47, height * 0.49);
      const base = Math.max(2, scale * 0.0165);
      for (let n = 0; n < points.length; n += 1) {
        const p = points[n];
        const role = roles[n];
        const k = ease(clamp((arrived / ARRIVE_MS) * 1.8 - p.seed * 0.8));
        const angle = p.seed * 6.283;
        const away = (1 - k) * (30 + p.seed * 90);
        const rz = p.z * cos - p.x * sin;
        const x = width / 2 + (p.x * cos + p.z * sin) * scale + Math.cos(angle) * away;
        const y = height * 0.52 + (p.y + rz * tilt) * scale + Math.sin(angle) * away;
        const depth = clamp(0.5 + rz * 0.7);
        const size = role === "empty" ? base * (0.62 + depth * 0.38) : base * 1.7;
        ctx.globalAlpha = k;
        ctx.fillStyle = role === "held" ? STOP : `rgba(${PAPER}, ${role === "approved" ? 1 : 0.16 + depth * 0.3})`;
        ctx.fillRect(x - size / 2, y - size / 2, size, size);
      }
      ctx.globalAlpha = 1;
    };

    const tick = (now: number) => {
      frame = 0;
      const delta = Math.min(50, now - (last || now));
      last = now;
      arrived = Math.min(ARRIVE_MS, arrived + delta);
      if (!motionPaused()) {
        clock += delta / 1000;
        pointer.x += (pointer.tx - pointer.x) * 0.06;
        pointer.y += (pointer.ty - pointer.y) * 0.06;
      }
      paint();
      schedule();
    };
    const running = () => !still && visible && !document.hidden && (arrived < ARRIVE_MS || !motionPaused());
    const schedule = () => {
      if (!frame && running()) frame = requestAnimationFrame(tick);
      else if (!running()) last = 0;
    };

    const build = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = canvas.clientWidth;
      height = canvas.clientHeight;
      if (!width || !height) return;
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      points = readBrain(width < 360 ? 1.9 : 1.5);
      roles = assignRoles(points.length, counts.current.approved, counts.current.held);
      paint();
    };
    redraw.current = () => {
      roles = assignRoles(points.length, counts.current.approved, counts.current.held);
      if (width) paint();
    };

    const move = (event: PointerEvent) => {
      const box = canvas.getBoundingClientRect();
      pointer.tx = clamp((event.clientX - box.left) / box.width) * 2 - 1;
      pointer.ty = clamp((event.clientY - box.top) / box.height) * 2 - 1;
    };
    const resize = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(build);
    const seen = typeof IntersectionObserver === "undefined" ? null : new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      schedule();
    });
    build();
    schedule();
    resize?.observe(canvas);
    seen?.observe(canvas);
    document.addEventListener("visibilitychange", schedule);
    window.addEventListener("brain:motion", schedule);
    window.addEventListener("pointermove", move, { passive: true });
    return () => {
      cancelAnimationFrame(frame);
      resize?.disconnect();
      seen?.disconnect();
      document.removeEventListener("visibilitychange", schedule);
      window.removeEventListener("brain:motion", schedule);
      window.removeEventListener("pointermove", move);
    };
  }, []);

  return <canvas ref={canvasRef} className={`ob-brain-field ${className}`.trim()} aria-hidden="true"/>;
}
