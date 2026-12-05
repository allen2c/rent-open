// Floor plans: <instance>/data/floor-plans/<listing id>.json, one per flat with a layout
// (so far estimated from visit photos). This file is the data model, the top view
// (an SVG string) and the walkable grid; src/house-tour.ts draws the same plan in 3D.
//
// Plan coordinates are metres: x to the right, y up the page (towards the rear of the
// flat). Every wall runs along x or y; openings are given as a span along the wall.

import { t } from "./i18n";

export type Opening = {
  kind: "door" | "window" | "sliding-door" | "grille";
  span: [number, number];
  sill?: number;
  head?: number;
  state?: "open" | "closed";
  openSpan?: [number, number]; // sliding door: the part that is slid open
  color?: string;
  name?: string;
  labelAt?: [number, number];
  // an open door's leaf: hinged at span[hinge], swung to the wall's +1 or -1 side, by 90
  // degrees (standing out from the wall) or 180 (folded back flat against it)
  leaf?: { hinge: 0 | 1; into: 1 | -1; color?: string; open?: 90 | 180 };
};
export type Wall = { id: string; axis: "x" | "y"; at: number; span: [number, number]; thickness: number; openings?: Opening[] };
export type Space = {
  id: string;
  name: string;
  kind: "living" | "kitchen" | "bedroom" | "bathroom" | "balcony" | "storage" | "outside";
  polygon: [number, number][];
  label: [number, number];
  inferred?: boolean; // not photographed: position and size worked out from what is around it
  walkable?: boolean;
  note?: string;
  ceilingHeight?: number; // when lower than the plan's (a bathroom's dropped ceiling)
};
export type FurnitureBox = {
  box: [number, number, number, number];
  z: [number, number];
  color: string;
  glass?: boolean;
  material?: "wood" | "fabric" | "plaid" | "patterned-tile"; // surface pattern in the 3D tour; plain colour when absent
};
export type Furniture = { name: string; label?: [number, number]; boxes: FurnitureBox[] };
// Where a photo was taken from, solved by scripts/calibrate_floor_plan_photos.py: position
// [x, y, height], yaw clockwise from the plan's up, pitch up, roll, vertical field of view (degrees).
export type PhotoCamera = { position: [number, number, number]; yaw: number; pitch: number; roll: number; fov: number };
export type PlanPhoto = {
  file: string;
  at: [number, number]; // rough spot, for the top view
  yaw: number;
  caption: string;
  camera?: PhotoCamera;
  size?: [number, number]; // pixels, for the photo's shape
};
export type Beam = { axis: "x" | "y"; at: number; span: [number, number]; drop: number; width: number };
export type FloorPlan = {
  listingId: string;
  source: string;
  ceilingHeight: number;
  edgeLabels?: { bottom?: string; top?: string };
  start: { at: [number, number]; yaw: number };
  spaces: Space[];
  walls: Wall[];
  beams?: Beam[];
  furniture: Furniture[];
  photos: PlanPhoto[];
};

// loaded on demand; keyed by listing id (the file name)
const files = new Map(
  Object.entries(import.meta.glob("@instance-data/floor-plans/*.json", { import: "default" })).map(([path, load]) => [
    path.split("/").pop()!.replace(/\.json$/, ""),
    load,
  ]),
);
export const hasFloorPlan = (listingId: string) => files.has(listingId);
const loaded = new Map<string, Promise<FloorPlan>>();
export function loadFloorPlan(listingId: string): Promise<FloorPlan> {
  if (!loaded.has(listingId)) loaded.set(listingId, files.get(listingId)!() as Promise<FloorPlan>);
  return loaded.get(listingId)!;
}

// --- geometry ------------------------------------------------------------------

export const PING_PER_SQUARE_METER = 0.3025;
export function polygonArea(polygon: [number, number][]): number {
  let twice = 0;
  polygon.forEach(([x, y], i) => {
    const [nx, ny] = polygon[(i + 1) % polygon.length];
    twice += x * ny - nx * y;
  });
  return Math.abs(twice) / 2;
}
export function insidePolygon(polygon: [number, number][], x: number, y: number): boolean {
  let inside = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
    const [xi, yi] = polygon[i];
    const [xj, yj] = polygon[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}
export const spaceAt = (plan: FloorPlan, x: number, y: number) => plan.spaces.find((s) => insidePolygon(s.polygon, x, y));
export const isWalkable = (space: Space) => space.walkable !== false;
export const indoorArea = (plan: FloorPlan) =>
  plan.spaces.filter((s) => s.kind !== "outside" && s.kind !== "balcony").reduce((sum, s) => sum + polygonArea(s.polygon), 0);

export function planBounds(plan: FloorPlan) {
  const xs = plan.spaces.flatMap((s) => s.polygon.map((p) => p[0]));
  const ys = plan.spaces.flatMap((s) => s.polygon.map((p) => p[1]));
  return { minX: Math.min(...xs), maxX: Math.max(...xs), minY: Math.min(...ys), maxY: Math.max(...ys) };
}

// The part of an opening people can walk through, or null (windows, closed doors).
export const passableSpan = (o: Opening): [number, number] | null =>
  o.kind === "door" && o.state !== "closed" ? o.span : o.kind === "sliding-door" ? (o.openSpan ?? null) : null;

// `span` minus the given holes, as sorted intervals.
export function minusSpans(span: [number, number], holes: [number, number][]): [number, number][] {
  const parts: [number, number][] = [];
  let from = span[0];
  for (const [a, b] of [...holes].sort((p, q) => p[0] - q[0])) {
    if (a > from) parts.push([from, Math.min(a, span[1])]);
    from = Math.max(from, b);
  }
  if (from < span[1]) parts.push([from, span[1]]);
  return parts;
}

// Axis-aligned rectangle [x0, y0, x1, y1] of a stretch of wall; `extend` lengthens
// both ends (walls are centre lines, so half a thickness closes the corners).
export function wallRect(wall: Wall, span: [number, number], thickness = wall.thickness, extend = 0): [number, number, number, number] {
  const [a, b] = [span[0] - extend, span[1] + extend];
  const [lo, hi] = [wall.at - thickness / 2, wall.at + thickness / 2];
  return wall.axis === "x" ? [a, lo, b, hi] : [lo, a, hi, b];
}
// The wall's full span, lengthened by half its thickness where it really ends.
export function solidSpans(wall: Wall, holes: [number, number][]): [number, number][] {
  const half = wall.thickness / 2;
  return minusSpans([wall.span[0] - half, wall.span[1] + half], holes);
}

// --- walkable grid and paths (for the 3D tour) ------------------------------------

export type WalkGrid = { cell: number; minX: number; minY: number; columns: number; rows: number; free: Uint8Array };

const GRID_CELL_METERS = 0.08;
// How close the viewer may stand to a wall or to furniture: closer than this a wall or a
// cabinet fills the whole view, but more would close the 0.75 m bathroom door and the
// strip beside the toilet.
const STANDING_GAP_METERS = 0.22;
export function buildWalkGrid(plan: FloorPlan): WalkGrid {
  const cell = GRID_CELL_METERS;
  const gap = STANDING_GAP_METERS;
  const bounds = planBounds(plan);
  const columns = Math.ceil((bounds.maxX - bounds.minX) / cell);
  const rows = Math.ceil((bounds.maxY - bounds.minY) / cell);
  const blocked: [number, number, number, number][] = [];
  for (const wall of plan.walls) {
    const holes = (wall.openings ?? []).map(passableSpan).filter((s): s is [number, number] => !!s);
    for (const span of solidSpans(wall, holes)) {
      const [x0, y0, x1, y1] = wallRect(wall, span);
      blocked.push([x0 - gap, y0 - gap, x1 + gap, y1 + gap]);
    }
  }
  // furniture standing on the floor (not wall-hung units above head height)
  for (const item of plan.furniture)
    for (const { box, z } of item.boxes)
      if (z[0] < 0.9 && z[1] > 0.15) blocked.push([box[0] - gap, box[1] - gap, box[2] + gap, box[3] + gap]);
  const walkable = plan.spaces.filter(isWalkable);
  const free = new Uint8Array(columns * rows);
  for (let row = 0; row < rows; row++)
    for (let column = 0; column < columns; column++) {
      const x = bounds.minX + (column + 0.5) * cell;
      const y = bounds.minY + (row + 0.5) * cell;
      if (!walkable.some((s) => insidePolygon(s.polygon, x, y))) continue;
      if (blocked.some(([x0, y0, x1, y1]) => x > x0 && x < x1 && y > y0 && y < y1)) continue;
      free[row * columns + column] = 1;
    }
  return { cell, minX: bounds.minX, minY: bounds.minY, columns, rows, free };
}

const cellOf = (grid: WalkGrid, x: number, y: number): [number, number] => [
  Math.floor((x - grid.minX) / grid.cell),
  Math.floor((y - grid.minY) / grid.cell),
];
const centerOf = (grid: WalkGrid, column: number, row: number): [number, number] => [
  grid.minX + (column + 0.5) * grid.cell,
  grid.minY + (row + 0.5) * grid.cell,
];
const isFree = (grid: WalkGrid, column: number, row: number) =>
  column >= 0 && row >= 0 && column < grid.columns && row < grid.rows && grid.free[row * grid.columns + column] === 1;
export const canStandAt = (grid: WalkGrid, x: number, y: number) => isFree(grid, ...cellOf(grid, x, y));

// Nearest spot a person can stand, within `reach` metres; null when there is none.
export function nearestStandingPoint(grid: WalkGrid, x: number, y: number, reach = 1.2): [number, number] | null {
  if (canStandAt(grid, x, y)) return [x, y];
  const [column, row] = cellOf(grid, x, y);
  const radius = Math.ceil(reach / grid.cell);
  let best: [number, number] | null = null;
  let bestDistance = Infinity;
  for (let dr = -radius; dr <= radius; dr++)
    for (let dc = -radius; dc <= radius; dc++) {
      if (!isFree(grid, column + dc, row + dr)) continue;
      const [cx, cy] = centerOf(grid, column + dc, row + dr);
      const distance = Math.hypot(cx - x, cy - y);
      if (distance < bestDistance && distance <= reach) [best, bestDistance] = [[cx, cy], distance];
    }
  return best;
}

function clearLine(grid: WalkGrid, a: [number, number], b: [number, number]): boolean {
  const steps = Math.ceil(Math.hypot(b[0] - a[0], b[1] - a[1]) / (grid.cell / 2));
  for (let i = 0; i <= steps; i++) {
    const t = steps ? i / steps : 0;
    if (!canStandAt(grid, a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)) return false;
  }
  return true;
}

// Shortest walk from `from` to `to` (A* over the grid, then straightened), or null.
export function findPath(grid: WalkGrid, from: [number, number], to: [number, number]): [number, number][] | null {
  const start = nearestStandingPoint(grid, from[0], from[1]);
  const goal = nearestStandingPoint(grid, to[0], to[1]);
  if (!start || !goal) return null;
  if (clearLine(grid, start, goal)) return [start, goal];
  const { columns } = grid;
  const [sc, sr] = cellOf(grid, ...start);
  const [gc, gr] = cellOf(grid, ...goal);
  const startIndex = sr * columns + sc;
  const goalIndex = gr * columns + gc;
  // 64-bit on purpose: with 32-bit costs a stored value can round above the sum that made it,
  // so equal-length routes keep "improving" each other and the search never ends
  const cost = new Float64Array(grid.free.length).fill(Infinity);
  const cameFrom = new Int32Array(grid.free.length).fill(-1);
  const heap: [number, number, number][] = [[0, startIndex, 0]]; // [estimated total, cell, cost so far]
  const push = (entry: [number, number, number]) => {
    let i = heap.push(entry) - 1;
    while (i > 0 && heap[(i - 1) >> 1][0] > heap[i][0]) {
      [heap[i], heap[(i - 1) >> 1]] = [heap[(i - 1) >> 1], heap[i]];
      i = (i - 1) >> 1;
    }
  };
  const pop = () => {
    const top = heap[0];
    const last = heap.pop()!;
    if (heap.length) {
      heap[0] = last;
      for (let i = 0; ; ) {
        const left = 2 * i + 1;
        let smallest = i;
        if (left < heap.length && heap[left][0] < heap[smallest][0]) smallest = left;
        if (left + 1 < heap.length && heap[left + 1][0] < heap[smallest][0]) smallest = left + 1;
        if (smallest === i) break;
        [heap[i], heap[smallest]] = [heap[smallest], heap[i]];
        i = smallest;
      }
    }
    return top;
  };
  cost[startIndex] = 0;
  while (heap.length) {
    const [, current, costSoFar] = pop();
    if (current === goalIndex) break;
    if (costSoFar > cost[current]) continue; // an older, longer way to this cell
    const column = current % columns;
    const row = (current - column) / columns;
    for (let dr = -1; dr <= 1; dr++)
      for (let dc = -1; dc <= 1; dc++) {
        if (!dr && !dc) continue;
        if (!isFree(grid, column + dc, row + dr)) continue;
        if (dr && dc && (!isFree(grid, column + dc, row) || !isFree(grid, column, row + dr))) continue; // no corner cutting
        const next = (row + dr) * columns + column + dc;
        const stepCost = cost[current] + (dr && dc ? Math.SQRT2 : 1);
        if (stepCost >= cost[next]) continue;
        cost[next] = stepCost;
        cameFrom[next] = current;
        push([stepCost + Math.hypot(column + dc - gc, row + dr - gr), next, stepCost]);
      }
  }
  if (cameFrom[goalIndex] < 0) return null;
  const cells: [number, number][] = [goal];
  for (let i = cameFrom[goalIndex]; i !== startIndex && i >= 0; i = cameFrom[i]) cells.push(centerOf(grid, i % columns, Math.floor(i / columns)));
  cells.push(start);
  cells.reverse();
  // straighten: from each kept point jump to the farthest later point in clear view
  const path: [number, number][] = [cells[0]];
  for (let i = 0; i < cells.length - 1; ) {
    let j = cells.length - 1;
    while (j > i + 1 && !clearLine(grid, cells[i], cells[j])) j--;
    path.push(cells[j]);
    i = j;
  }
  return path;
}

// --- top view (SVG) ---------------------------------------------------------------

const UNITS_PER_METER = 100;
const MARGIN_METERS = 0.55;
export function planProjection(plan: FloorPlan) {
  const b = planBounds(plan);
  return {
    x: (x: number) => (x - b.minX + MARGIN_METERS) * UNITS_PER_METER,
    y: (y: number) => (b.maxY - y + MARGIN_METERS) * UNITS_PER_METER,
    width: (b.maxX - b.minX + 2 * MARGIN_METERS) * UNITS_PER_METER,
    height: (b.maxY - b.minY + 2 * MARGIN_METERS) * UNITS_PER_METER,
    bounds: b,
  };
}

const FLOOR_FILL: Record<Space["kind"], string> = {
  living: "#f6f1e7",
  bedroom: "#f3ecdf",
  kitchen: "#f1eee0",
  bathroom: "#e3ecef",
  balcony: "#f6ecc9",
  storage: "url(#fp-hatch)",
  outside: "url(#fp-hatch-light)",
};
const WALL_COLOR = "#3b3f45";
const escapeXml = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

// `photos`: draw where each photo was taken (data-photo="<file>"). Spaces carry
// data-space="<id>" so a caller can make rooms clickable.
export function floorPlanSvg(plan: FloorPlan, options: { photos?: boolean; labels?: boolean } = {}): string {
  const { photos = true, labels = true } = options;
  const p = planProjection(plan);
  const U = UNITS_PER_METER;
  const rect = ([x0, y0, x1, y1]: [number, number, number, number], attributes: string) =>
    `<rect x="${p.x(x0).toFixed(1)}" y="${p.y(y1).toFixed(1)}" width="${((x1 - x0) * U).toFixed(1)}" height="${((y1 - y0) * U).toFixed(1)}" ${attributes}/>`;
  const points = (polygon: [number, number][]) => polygon.map(([x, y]) => `${p.x(x).toFixed(1)},${p.y(y).toFixed(1)}`).join(" ");
  const text = (x: number, y: number, content: string, cls: string, dy = 0) =>
    `<text x="${p.x(x).toFixed(1)}" y="${(p.y(y) + dy).toFixed(1)}" class="${cls}">${escapeXml(content)}</text>`;

  const floors = plan.spaces
    .map(
      (s) =>
        `<polygon points="${points(s.polygon)}" fill="${FLOOR_FILL[s.kind]}" data-space="${s.id}" class="fp-space${isWalkable(s) ? " walkable" : ""}${
          s.inferred ? " inferred" : ""
        }"><title>${escapeXml(s.note ?? s.name)}</title></polygon>`,
    )
    .join("");

  const furniture = plan.furniture
    .map((item) => {
      const boxes = item.boxes
        .filter(({ z }) => z[0] < 1.2)
        .map(({ box, color, glass }) => rect(box, `fill="${glass ? "none" : color}" class="fp-furniture${glass ? " glass" : ""}"`))
        .join("");
      return boxes + (labels && item.label ? text(item.label[0], item.label[1], item.name, "fp-furniture-label", 7) : "");
    })
    .join("");

  const walls = plan.walls
    .map((wall) => {
      const openings = wall.openings ?? [];
      const solid = solidSpans(
        wall,
        openings.map((o) => o.span),
      )
        .map((span) => rect(wallRect(wall, span), `fill="${WALL_COLOR}"`))
        .join("");
      const holes = openings
        .map((o) => {
          if (o.kind === "window") {
            const [x0, y0, x1, y1] = wallRect(wall, o.span);
            const mid = wall.axis === "x" ? `M${p.x(x0)} ${p.y(wall.at)}H${p.x(x1)}` : `M${p.x(wall.at)} ${p.y(y0)}V${p.y(y1)}`;
            return rect([x0, y0, x1, y1], `class="fp-window"`) + `<path d="${mid}" class="fp-window-line"/>`;
          }
          if (o.kind === "grille") return rect(wallRect(wall, o.span, wall.thickness * 0.55), `class="fp-grille"`);
          if (o.kind === "sliding-door")
            return minusSpans(o.span, o.openSpan ? [o.openSpan] : [])
              .map((span) => rect(wallRect(wall, span, wall.thickness * 0.5), `class="fp-sliding-door"`))
              .join("");
          if (o.state === "closed")
            return rect(wallRect(wall, o.span, wall.thickness * 0.6), `fill="${o.color ?? "#b98a52"}" class="fp-door-closed"`);
          return rect(wallRect(wall, o.span, wall.thickness * 0.25), `class="fp-door-open"`);
        })
        .join("");
      const names = labels
        ? openings.map((o) => (o.name && o.labelAt ? text(o.labelAt[0], o.labelAt[1], o.name, "fp-door-label", 7) : "")).join("")
        : "";
      return solid + holes + names;
    })
    .join("");

  const spaceLabels = labels
    ? plan.spaces
        .map((s) => {
          const outside = s.kind === "outside";
          const name = text(s.label[0], s.label[1], s.name + (s.inferred ? t.inferredSuffix : ""), `fp-space-name${outside ? " small" : ""}`, outside ? 8 : -4);
          const area = outside ? "" : text(s.label[0], s.label[1], `${s.inferred ? t.aboutPrefix : ""}${polygonArea(s.polygon).toFixed(1)} m²`, "fp-space-area", 24);
          return name + area;
        })
        .join("")
    : "";

  const photoMarks = photos
    ? plan.photos
        .map((photo) => {
          const [cx, cy] = [p.x(photo.at[0]), p.y(photo.at[1])];
          const ray = (degrees: number, reach: number) => {
            const radians = (degrees * Math.PI) / 180;
            return `${(cx + Math.sin(radians) * reach).toFixed(1)} ${(cy - Math.cos(radians) * reach).toFixed(1)}`;
          };
          const reach = 0.5 * U;
          return `<g class="fp-photo" data-photo="${escapeXml(photo.file)}" tabindex="0" role="button" aria-label="${escapeXml(t.photoAria(photo.caption))}">
            <title>${escapeXml(photo.caption)}</title>
            <circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${0.34 * U}" class="fp-photo-hit"/>
            <path d="M${cx.toFixed(1)} ${cy.toFixed(1)}L${ray(photo.yaw - 27, reach)}A${reach} ${reach} 0 0 1 ${ray(photo.yaw + 27, reach)}Z" class="fp-photo-cone"/>
            <circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${0.115 * U}" class="fp-photo-dot"/>
          </g>`;
        })
        .join("")
    : "";

  const b = p.bounds;
  const middle = (b.minX + b.maxX) / 2;
  const edges = labels
    ? (plan.edgeLabels?.bottom ? text(middle, b.minY, plan.edgeLabels.bottom, "fp-edge", 42) : "") +
      (plan.edgeLabels?.top ? text(middle, b.maxY, plan.edgeLabels.top, "fp-edge", -22) : "") +
      `<path d="M${p.x(b.minX)} ${p.y(b.minY) + 30}h${U}" class="fp-scale"/>` +
      `<text x="${p.x(b.minX) + U / 2}" y="${p.y(b.minY) + 50}" class="fp-edge small">${t.oneMeter}</text>`
    : "";

  return `<svg class="floor-plan-svg" viewBox="0 0 ${p.width.toFixed(0)} ${p.height.toFixed(0)}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="${t.floorPlan}">
    <defs>
      <pattern id="fp-hatch" width="16" height="16" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <rect width="16" height="16" fill="#eeece8"/><path d="M0 0V16" stroke="#c8c3ba" stroke-width="5"/>
      </pattern>
      <pattern id="fp-hatch-light" width="16" height="16" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <rect width="16" height="16" fill="#f7f6f3"/><path d="M0 0V16" stroke="#e2dfd8" stroke-width="4"/>
      </pattern>
    </defs>
    ${floors}${furniture}${walls}${spaceLabels}${edges}${photoMarks}
  </svg>`;
}
