/** The Truly Agentic brain drawing, read into a grid of squares. */

const OUTLINES = [
  "M11 41C5 39 2 33 4 27C4 20 9 14 16 12C20 7 28 5 35 6C43 5 51 9 55 15C61 19 63 27 60 33C60 38 55 42 50 41.5C46 43 41 43 38 43C35 48 28 50 23 47C19 48 14 46 11 41Z",
  "M42 44C47 42 56 41 58 44C60 48 55 53 49 53C43 53 39 49 42 44Z",
  "M34 46L41 46C41 51 43 56 46 61L39 61C37 56 35 51 34 46Z",
];

/** Cut out of the outline, so they read as gaps between squares. */
const FOLDS = [
  "M10 37C18 37 24 33 31 32C37 31 42 28 45 24",
  "M31 7C29 12 33 15 30 20C28 24 31 27 29 31",
  "M38 7C37 12 41 15 38 20C37 23 39 25 38 27",
  "M22 9C20 14 24 17 21 22C19 26 22 29 20 33",
  "M14 14C13 19 16 21 14 26C13 29 14 32 13 35",
  "M6 24C9 24 10 27 9 31",
  "M46 9C44 14 48 17 49 22",
  "M60 25C55 24 52 27 47 28C45 29 44 32 41 33",
  "M54 16C53 19 56 21 55 24",
  "M58 35C53 33 49 35 45 37",
  "M16 43C22 42 28 40 36 39",
  "M44 46C49 45 54 45 58 46",
  "M43 49.5C48 49 53 49 56 49.5",
];

export type BrainPoint = { x: number; y: number; z: number; seed: number };
export type PointRole = "empty" | "approved" | "held";

const random = (n: number) => {
  const s = Math.sin(n * 91.3458) * 47453.5453;
  return s - Math.floor(s);
};

export function readBrain(step: number): BrainPoint[] {
  const size = 256;
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx || typeof Path2D === "undefined") return [];
  ctx.scale(size / 64, size / 64);
  ctx.fillStyle = "#fff";
  for (const outline of OUTLINES) ctx.fill(new Path2D(outline));
  ctx.globalCompositeOperation = "destination-out";
  ctx.lineCap = "round";
  ctx.lineWidth = 1.5;
  for (const fold of FOLDS) ctx.stroke(new Path2D(fold));
  const data = ctx.getImageData(0, 0, size, size).data;
  const points: BrainPoint[] = [];
  for (let y = step / 2; y < 64; y += step) {
    for (let x = step / 2; x < 64; x += step) {
      const i = (Math.floor((y * size) / 64) * size + Math.floor((x * size) / 64)) * 4;
      if (data[i + 3] < 120) continue;
      const nx = (x - 32) / 31;
      const ny = (y - 27) / 24;
      const depth = Math.sqrt(Math.max(0.02, 1 - nx * nx * 0.92 - ny * ny * 0.8));
      points.push({ x: (x - 32) / 32, y: (y - 32) / 32, z: depth * 0.62, seed: random(points.length + 1) });
    }
  }
  return points;
}

/**
 * Which square stands for what. One square is one item while they fit; past
 * that the two groups keep their true proportion. A held item is never
 * rounded away, because it is the one that needs a person.
 */
export function assignRoles(total: number, approved: number, held: number): PointRole[] {
  const roles: PointRole[] = Array.from({ length: total }, () => "empty");
  const sum = approved + held;
  if (!total || !sum) return roles;
  const lit = Math.min(total, sum);
  const heldCount = held === 0 ? 0 : sum <= total ? held : Math.max(1, Math.round((held / sum) * lit));
  // Walk the grid by the golden ratio so items spread over the whole brain and
  // an item keeps its place when the next one arrives.
  const order = Array.from({ length: total }, (_, n) => n)
    .sort((a, b) => ((a * 0.618034) % 1) - ((b * 0.618034) % 1));
  for (let n = 0; n < lit; n += 1) roles[order[n]] = n < lit - heldCount ? "approved" : "held";
  return roles;
}
