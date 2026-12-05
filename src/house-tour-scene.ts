// The 3D model of a floor plan for the house tour (src/house-tour.ts).
//
// Everything is built in plan coordinates (x right, y up the plan, z up; metres) and
// written into a handful of merged meshes, one per surface pattern. Light is not computed
// while drawing: every vertex gets its brightness once, here, from the ceiling lamps
// (with shadows) and from how boxed-in the spot is (ambient occlusion). That is what
// makes corners, the undersides of beams and the floor around furniture read as real
// shapes, and it costs nothing per frame on a phone.
import * as THREE from "three";
import { type FloorPlan, type Opening, type Space, type Wall, insidePolygon, isWalkable, minusSpans, solidSpans, spaceAt, wallRect } from "./floor-plan";

type Vec3 = [number, number, number];
type Rect = [number, number, number, number]; // x0, y0, x1, y1
type Pattern = "plain" | "wood" | "laminate" | "kitchen-tile" | "balcony-tile" | "bathroom-tile" | "mosaic" | "plaid" | "fabric" | "patterned-tile" | "glass" | "frosted-glass" | "night-glass";

const DOOR_FRAME_COLOR = "#e6d8b4";
const BRONZE = "#3a2c25"; // window and sliding door frames
const NIGHT = "#10151c"; // outside the windows: the visit was in the evening
const AMBIENT_OCCLUSION_REACH = 1.0; // metres
const LAMP_REACH = 7.5;
const LAMP_STRENGTH = 1.6;

export type TourScene = {
  scene: THREE.Scene;
  solids: THREE.Object3D[]; // what a tap can land on
  marks: THREE.Sprite[]; // one per photo, userData.photo is its index
  ring: THREE.Mesh;
  vertexCount: number;
  bakeMilliseconds: number;
};

// Sprites and helpers live on this layer, apart from the solid model on layer 0.
export const OVERLAY_LAYER = 1;

// --- textures drawn on a canvas (no image files) -------------------------------------

function seededRandom(seed: number) {
  return () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);
}
function canvasTexture(pixels: number, meters: number, draw: (c: CanvasRenderingContext2D, size: number) => void) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = pixels;
  draw(canvas.getContext("2d")!, pixels);
  const texture = new THREE.CanvasTexture(canvas);
  texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
  texture.repeat.set(1 / meters, 1 / meters); // UVs are in metres
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 8;
  return texture;
}
// Pale grey wood-look planks, 20 cm wide, running along x like the ones in the flat.
const laminateTexture = () =>
  canvasTexture(1024, 2.4, (c, size) => {
    const random = seededRandom(7);
    const rows = 12;
    const plank = size / rows;
    for (let row = 0; row < rows; row++) {
      let x = -random() * size * 0.5;
      while (x < size) {
        const length = size * (0.42 + random() * 0.2);
        const tone = 190 + Math.floor(random() * 9);
        c.fillStyle = `rgb(${tone},${tone - 1},${tone - 3})`;
        c.fillRect(x, row * plank, length, plank);
        for (let i = 0; i < 26; i++) {
          // grain: long faint streaks
          c.fillStyle = `rgba(${random() < 0.5 ? "110,106,100" : "255,255,255"},${0.06 + random() * 0.12})`;
          c.fillRect(x + random() * length, row * plank + random() * plank, length * (0.15 + random() * 0.5), 1 + random() * 1.5);
        }
        c.fillStyle = "rgba(96,92,86,.26)";
        c.fillRect(x, row * plank, 2, plank);
        x += length;
      }
      c.fillStyle = "rgba(96,92,86,.22)";
      c.fillRect(0, row * plank, size, 2);
    }
  });
// Neutral wood grain: nearly white, so each piece's own colour (in the vertex colours) tints it.
const woodTexture = () =>
  canvasTexture(512, 1.2, (c, size) => {
    const random = seededRandom(11);
    c.fillStyle = "#f4f1ee";
    c.fillRect(0, 0, size, size);
    for (let i = 0; i < 420; i++) {
      const y = random() * size;
      c.fillStyle = `rgba(${random() < 0.7 ? "40,22,8" : "255,244,230"},${0.04 + random() * 0.12})`;
      c.fillRect(random() * size - size * 0.3, y, size * (0.3 + random() * 0.9), 1 + random() * 2.2);
    }
  });
const tileTexture = (tile: string, grout: string, tilesAcross: number, meters: number, pixels = 256) =>
  canvasTexture(pixels, meters, (c, size) => {
    c.fillStyle = tile;
    c.fillRect(0, 0, size, size);
    c.fillStyle = grout;
    const step = size / tilesAcross;
    for (let i = 0; i < tilesAcross; i++) {
      c.fillRect(i * step, 0, 2.5, size);
      c.fillRect(0, i * step, size, 2.5);
    }
  });
const mosaicTexture = () =>
  canvasTexture(256, 0.4, (c, size) => {
    const random = seededRandom(3);
    const step = size / 8;
    for (let row = 0; row < 8; row++)
      for (let column = 0; column < 8; column++) {
        c.fillStyle = random() < 0.5 ? "#e3c477" : "#f1ecdc";
        c.fillRect(column * step, row * step, step, step);
      }
    c.fillStyle = "rgba(120,110,90,.35)";
    for (let i = 0; i < 8; i++) {
      c.fillRect(i * step, 0, 1.5, size);
      c.fillRect(0, i * step, size, 1.5);
    }
  });
const plaidTexture = () =>
  canvasTexture(256, 0.22, (c, size) => {
    c.fillStyle = "#f3efe2";
    c.fillRect(0, 0, size, size);
    for (const [at, width, color] of [
      [0.08, 0.2, "rgba(150,140,100,.3)"],
      [0.55, 0.2, "rgba(150,140,100,.3)"],
      [0.36, 0.03, "rgba(120,70,50,.45)"],
      [0.83, 0.03, "rgba(70,70,70,.35)"],
    ] as [number, number, string][]) {
      c.fillStyle = color;
      c.fillRect(at * size, 0, width * size, size);
      c.fillRect(0, at * size, size, width * size);
    }
  });
// One decorative tile (about 20 cm): a cream square with an olive-and-ochre medallion.
const patternedTileTexture = () =>
  canvasTexture(128, 0.2, (c, size) => {
    c.fillStyle = "#e9e3c8";
    c.fillRect(0, 0, size, size);
    const half = size / 2;
    for (const [radius, color] of [
      [0.46, "#8f9b62"],
      [0.36, "#e9e3c8"],
      [0.27, "#cdb05a"],
      [0.13, "#6f8257"],
    ] as [number, string][]) {
      c.fillStyle = color;
      c.beginPath();
      c.arc(half, half, radius * size, 0, Math.PI * 2);
      c.fill();
    }
    c.fillStyle = "#8f9b62";
    for (const [x, y] of [[0, 0], [1, 0], [0, 1], [1, 1]]) {
      c.beginPath();
      c.arc(x * size, y * size, 0.17 * size, 0, Math.PI * 2);
      c.fill();
    }
    c.strokeStyle = "rgba(120,112,84,.6)";
    c.lineWidth = 2;
    c.strokeRect(0, 0, size, size);
  });
const fabricTexture = () =>
  canvasTexture(128, 0.12, (c, size) => {
    const random = seededRandom(5);
    c.fillStyle = "#f6f4f0";
    c.fillRect(0, 0, size, size);
    for (let i = 0; i < 900; i++) {
      c.fillStyle = `rgba(90,80,60,${random() * 0.12})`;
      c.fillRect(random() * size, random() * size, 2, 2);
    }
  });

function labelSprite(textContent: string, background: string, color: string) {
  const canvas = document.createElement("canvas");
  const c = canvas.getContext("2d")!;
  const font = "600 44px system-ui, -apple-system, 'PingFang TC', 'Noto Sans TC', sans-serif";
  c.font = font;
  canvas.width = Math.ceil(c.measureText(textContent).width) + 48;
  canvas.height = 76;
  c.font = font;
  c.fillStyle = background;
  c.beginPath();
  c.roundRect(0, 0, canvas.width, canvas.height, 20);
  c.fill();
  c.fillStyle = color;
  c.textBaseline = "middle";
  c.fillText(textContent, 24, canvas.height / 2 + 2);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true }));
  sprite.scale.set((canvas.width / canvas.height) * 0.17, 0.17, 1);
  sprite.layers.set(OVERLAY_LAYER);
  return sprite;
}

function cameraMarkTexture() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 128;
  const c = canvas.getContext("2d")!;
  c.fillStyle = "#4263eb";
  c.beginPath();
  c.arc(64, 64, 58, 0, Math.PI * 2);
  c.fill();
  c.strokeStyle = "#fff";
  c.lineWidth = 7;
  c.stroke();
  c.fillStyle = "#fff"; // a small camera: body, viewfinder bump, lens
  c.beginPath();
  c.roundRect(30, 46, 68, 46, 8);
  c.fill();
  c.fillRect(50, 36, 28, 14);
  c.fillStyle = "#4263eb";
  c.beginPath();
  c.arc(64, 69, 14, 0, Math.PI * 2);
  c.fill();
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

// --- baked light ---------------------------------------------------------------------

// Rays against the plan's solid boxes. Boxes are [x0, y0, z0, x1, y1, z1] in one flat array.
function makeLightBaker(boxes: number[], ceiling: number, lamps: { at: Vec3; strength: number }[]) {
  const solid = new Float64Array(boxes);
  const count = solid.length / 6;
  const near = new Int32Array(count); // boxes close enough to matter for the current vertex
  let nearCount = 0;

  // Distance along the ray to box `b`, or Infinity; 0 when the ray starts inside it.
  function hit(b: number, ox: number, oy: number, oz: number, dx: number, dy: number, dz: number, reach: number) {
    let from = 0;
    let to = reach;
    const o = b * 6;
    for (let axis = 0; axis < 3; axis++) {
      const origin = axis === 0 ? ox : axis === 1 ? oy : oz;
      const direction = axis === 0 ? dx : axis === 1 ? dy : dz;
      const lo = solid[o + axis];
      const hi = solid[o + 3 + axis];
      if (Math.abs(direction) < 1e-9) {
        if (origin < lo || origin > hi) return Infinity;
        continue;
      }
      let a = (lo - origin) / direction;
      let c = (hi - origin) / direction;
      if (a > c) [a, c] = [c, a];
      if (a > from) from = a;
      if (c < to) to = c;
      if (from > to) return Infinity;
    }
    return from;
  }

  // 12 directions over the hemisphere around each of the six axis normals, weighted by cosine
  const hemisphere = new Map<string, number[]>();
  function directionsFor(n: Vec3) {
    const key = n.join();
    if (!hemisphere.has(key)) {
      const t1: Vec3 = n[2] !== 0 ? [1, 0, 0] : [0, 0, 1];
      const t2: Vec3 = [n[1] * t1[2] - n[2] * t1[1], n[2] * t1[0] - n[0] * t1[2], n[0] * t1[1] - n[1] * t1[0]];
      const list: number[] = [];
      for (const [tilt, turns, offset] of [[0.55, 5, 0.3], [1.15, 7, 0]] as const)
        for (let i = 0; i < turns; i++) {
          const around = offset + (i / turns) * Math.PI * 2;
          const [s, c] = [Math.sin(tilt), Math.cos(tilt)];
          list.push(
            n[0] * c + (t1[0] * Math.cos(around) + t2[0] * Math.sin(around)) * s,
            n[1] * c + (t1[1] * Math.cos(around) + t2[1] * Math.sin(around)) * s,
            n[2] * c + (t1[2] * Math.cos(around) + t2[2] * Math.sin(around)) * s,
            c,
          );
        }
      hemisphere.set(key, list);
    }
    return hemisphere.get(key)!;
  }

  // Brightness (about 0.3 to 1.1) of a surface point `p` facing `n`.
  return function light(p: Vec3, n: Vec3): number {
    const [ox, oy, oz] = [p[0] + n[0] * 0.012, p[1] + n[1] * 0.012, p[2] + n[2] * 0.012];
    const reach = AMBIENT_OCCLUSION_REACH;
    nearCount = 0;
    for (let b = 0; b < count; b++) {
      const o = b * 6;
      if (ox > solid[o] - reach && ox < solid[o + 3] + reach && oy > solid[o + 1] - reach && oy < solid[o + 4] + reach && oz > solid[o + 2] - reach && oz < solid[o + 5] + reach)
        near[nearCount++] = b;
    }
    const directions = directionsFor(n);
    let blocked = 0;
    let total = 0;
    for (let i = 0; i < directions.length; i += 4) {
      const [dx, dy, dz, weight] = [directions[i], directions[i + 1], directions[i + 2], directions[i + 3]];
      let nearest = reach;
      if (dz < -1e-6) nearest = Math.min(nearest, -oz / dz); // the floor
      else if (dz > 1e-6) nearest = Math.min(nearest, (ceiling - oz) / dz);
      if (nearest < 0) nearest = 0;
      for (let k = 0; k < nearCount && nearest > 0; k++) {
        const t = hit(near[k], ox, oy, oz, dx, dy, dz, nearest);
        if (t < nearest) nearest = t;
      }
      const closeness = 1 - nearest / reach;
      blocked += weight * closeness * closeness;
      total += weight;
    }
    const open = 1 - blocked / total;
    const ambient = n[2] > 0.5 ? 0.8 : n[2] < -0.5 ? 0.88 : 0.76;
    let direct = 0;
    for (const lamp of lamps) {
      const [lx, ly, lz] = [lamp.at[0] - ox, lamp.at[1] - oy, lamp.at[2] - oz];
      const distance = Math.hypot(lx, ly, lz);
      if (distance > LAMP_REACH || distance < 1e-3) continue;
      const facing = (n[0] * lx + n[1] * ly + n[2] * lz) / distance;
      if (facing <= 0.02) continue;
      let lit = true;
      for (let b = 0; b < count; b++)
        if (hit(b, ox, oy, oz, lx / distance, ly / distance, lz / distance, distance - 0.06) < Infinity) {
          lit = false;
          break;
        }
      if (!lit) continue;
      const downward = 0.35 + 0.65 * Math.max(0, lz / distance); // a flush ceiling lamp shines mostly down
      direct += (lamp.strength * facing * downward) / (distance * distance + 0.8);
    }
    return Math.min(1.1, ambient * (0.4 + 0.6 * open) + direct);
  };
}

// Where to put vertices along an edge of `length` metres: close together near both ends,
// where the light changes fastest (corners), and up to half a metre apart in the middle.
function ticks(length: number): number[] {
  if (length <= 0.18) return [0, length];
  if (length <= 0.6) return [0, 0.06, length - 0.06, length];
  const edge = [0, 0.06, 0.16, 0.34];
  const inner = length - 0.68;
  const steps = Math.max(1, Math.ceil(inner / 0.5));
  const middle = Array.from({ length: steps - 1 }, (_, i) => 0.34 + (inner * (i + 1)) / steps);
  return [...edge, ...middle, ...edge.map((t) => length - t).reverse()];
}

// --- the scene -----------------------------------------------------------------------

export function buildTourScene(plan: FloorPlan): TourScene {
  const started = performance.now();
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(NIGHT);
  const height = plan.ceilingHeight;

  // which room a stretch of wall faces on each side decides its finish there
  const facing = (wall: Wall, span: number[], side: 1 | -1) => {
    const middle = (span[0] + span[1]) / 2;
    const off = wall.at + side * (wall.thickness / 2 + 0.12);
    return wall.axis === "x" ? spaceAt(plan, middle, off) : spaceAt(plan, off, middle);
  };
  const wallPattern: Partial<Record<Space["kind"], [Pattern, string]>> = {
    kitchen: ["kitchen-tile", "#ffffff"],
    bathroom: ["plain", "#dcdedc"],
    balcony: ["balcony-tile", "#ffffff"],
    outside: ["plain", "#d9d6cf"],
  };
  const PAINT: [Pattern, string] = ["plain", "#f4f2ed"];
  const finish = (wall: Wall, span: number[], side: 1 | -1) => wallPattern[facing(wall, span, side)?.kind ?? "outside"] ?? PAINT;
  const floorPattern: Record<Space["kind"], [Pattern, string]> = {
    living: ["laminate", "#ffffff"],
    bedroom: ["laminate", "#ffffff"],
    kitchen: ["laminate", "#ffffff"],
    bathroom: ["bathroom-tile", "#ffffff"],
    balcony: ["mosaic", "#ffffff"],
    storage: ["plain", "#bdb9b1"],
    outside: ["plain", "#b9b6ae"],
  };

  // the wall pieces: each wall minus its openings, cut where other walls meet it
  type Piece = { wall: Wall; span: [number, number]; startsSpan: boolean; endsSpan: boolean };
  const pieces: Piece[] = [];
  for (const wall of plan.walls) {
    const junctions = plan.walls
      .filter((o) => o.axis !== wall.axis && o.at > wall.span[0] + 0.01 && o.at < wall.span[1] - 0.01 && wall.at > o.span[0] - 0.01 && wall.at < o.span[1] + 0.01)
      .map((o) => o.at)
      .sort((p, q) => p - q);
    for (const span of solidSpans(wall, (wall.openings ?? []).map((o) => o.span))) {
      const cuts = [span[0], ...junctions.filter((j) => j > span[0] + 0.01 && j < span[1] - 0.01), span[1]];
      for (let i = 0; i < cuts.length - 1; i++) pieces.push({ wall, span: [cuts[i], cuts[i + 1]], startsSpan: i === 0, endsSpan: i === cuts.length - 2 });
    }
  }
  const leafRect = (wall: Wall, o: Opening): Rect | null => {
    if (!o.leaf) return null;
    const length = o.span[1] - o.span[0] - 0.09;
    const flat = o.leaf.open === 180;
    const along: [number, number] = flat
      ? o.leaf.hinge === 0 ? [o.span[0] - length, o.span[0]] : [o.span[1], o.span[1] + length]
      : o.leaf.hinge === 0 ? [o.span[0] + 0.045, o.span[0] + 0.085] : [o.span[1] - 0.085, o.span[1] - 0.045];
    const face = wall.at + (o.leaf.into * wall.thickness) / 2;
    const across = [face, face + o.leaf.into * (flat ? 0.04 : length)].sort((a, b) => a - b);
    return wall.axis === "x" ? [along[0], across[0], along[1], across[1]] : [across[0], along[0], across[1], along[1]];
  };

  // everything that blocks light
  const solidBoxes: number[] = [];
  const blocks = ([x0, y0, x1, y1]: number[], [z0, z1]: number[]) => solidBoxes.push(x0, y0, z0, x1, y1, z1);
  for (const { wall, span } of pieces) blocks(wallRect(wall, span), [0, height]);
  for (const wall of plan.walls)
    for (const o of wall.openings ?? []) {
      const head = o.head ?? 2.05;
      if ((o.sill ?? 0) > 0) blocks(wallRect(wall, o.span), [0, o.sill!]);
      if (head < height) blocks(wallRect(wall, o.span), [head, height]);
      if (o.kind === "door" && o.state === "closed") blocks(wallRect(wall, o.span, 0.045), [0, head]);
      const leaf = leafRect(wall, o);
      if (leaf) blocks(leaf, [0, head - 0.05]);
    }
  for (const beam of plan.beams ?? []) {
    const [lo, hi] = [beam.at - beam.width / 2, beam.at + beam.width / 2];
    blocks(beam.axis === "x" ? [beam.span[0], lo, beam.span[1], hi] : [lo, beam.span[0], hi, beam.span[1]], [height - beam.drop, height]);
  }
  for (const item of plan.furniture) for (const part of item.boxes) if (!part.glass) blocks(part.box, part.z);
  for (const space of plan.spaces) {
    // a dropped ceiling is a slab over the room
    if (!space.ceilingHeight || space.ceilingHeight >= height) continue;
    const xs = space.polygon.map((p) => p[0]);
    const ys = space.polygon.map((p) => p[1]);
    blocks([Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], [space.ceilingHeight, height]);
  }
  const lit = (space: Space) => isWalkable(space) && space.kind !== "outside";
  const lampAt = (space: Space): Vec3 => [space.label[0], space.label[1], (space.ceilingHeight ?? height) - 0.1];
  const light = makeLightBaker(
    solidBoxes,
    height,
    plan.spaces.filter(lit).map((space) => ({ at: lampAt(space), strength: space.kind === "balcony" ? LAMP_STRENGTH * 0.6 : LAMP_STRENGTH })),
  );

  // --- geometry, gathered per surface pattern ---
  type Batch = { positions: number[]; normals: number[]; uvs: number[]; colors: number[]; indices: number[] };
  const batches = new Map<Pattern, Batch>();
  const batch = (pattern: Pattern) => {
    if (!batches.has(pattern)) batches.set(pattern, { positions: [], normals: [], uvs: [], colors: [], indices: [] });
    return batches.get(pattern)!;
  };
  const linear = new Map<string, THREE.Color>();
  const colorOf = (hex: string) => {
    if (!linear.has(hex)) linear.set(hex, new THREE.Color(hex));
    return linear.get(hex)!;
  };
  type Look = { pattern: Pattern; color: string; flat?: number; upright?: boolean }; // flat: fixed brightness, no baking; upright: pattern turned 90 degrees
  let vertexCount = 0;

  // A flat rectangle from `origin` along unit vectors u and v, facing `n`.
  function quad(look: Look, origin: Vec3, u: Vec3, uLength: number, v: Vec3, vLength: number, n: Vec3) {
    if (uLength <= 1e-6 || vLength <= 1e-6) return;
    const target = batch(look.pattern);
    const us = look.flat == null ? ticks(uLength) : [0, uLength];
    const vs = look.flat == null ? ticks(vLength) : [0, vLength];
    const base = target.positions.length / 3;
    const tint = colorOf(look.color);
    for (const b of vs)
      for (const a of us) {
        const p: Vec3 = [origin[0] + u[0] * a + v[0] * b, origin[1] + u[1] * a + v[1] * b, origin[2] + u[2] * a + v[2] * b];
        const brightness = look.flat ?? light(p, n);
        target.positions.push(p[0], p[2], -p[1]);
        target.normals.push(n[0], n[2], -n[1]);
        // patterns are laid out in world metres, so they run on across neighbouring pieces
        const [s, t] = Math.abs(n[2]) > 0.5 ? [p[0], p[1]] : Math.abs(n[0]) > 0.5 ? [p[1], p[2]] : [p[0], p[2]];
        target.uvs.push(look.upright ? t : s, look.upright ? s : t);
        target.colors.push(tint.r * brightness, tint.g * brightness, tint.b * brightness);
      }
    vertexCount += us.length * vs.length;
    // counter-clockwise seen from the side the normal points to (three.js axes: x, z, -y)
    const cross: Vec3 = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
    const flip = cross[0] * n[0] + cross[1] * n[1] + cross[2] * n[2] < 0;
    for (let j = 0; j < vs.length - 1; j++)
      for (let i = 0; i < us.length - 1; i++) {
        const a = base + j * us.length + i;
        const [b, c, d] = [a + 1, a + us.length, a + us.length + 1];
        if (flip) target.indices.push(a, c, b, b, c, d);
        else target.indices.push(a, b, c, b, d, c);
      }
  }

  type Face = "+x" | "-x" | "+y" | "-y" | "top" | "bottom";
  // A box; `looks` overrides the look of single faces, `skip` leaves faces out.
  function box([x0, y0, x1, y1]: number[], [z0, z1]: number[], look: Look, options: { looks?: Partial<Record<Face, Look>>; skip?: Face[] } = {}) {
    const face = (name: Face, origin: Vec3, u: Vec3, uLength: number, v: Vec3, vLength: number, n: Vec3) => {
      if (options.skip?.includes(name)) return;
      quad(options.looks?.[name] ?? look, origin, u, uLength, v, vLength, n);
    };
    const [X, Y, Z]: Vec3[] = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
    face("+x", [x1, y0, z0], Y, y1 - y0, Z, z1 - z0, [1, 0, 0]);
    face("-x", [x0, y0, z0], Y, y1 - y0, Z, z1 - z0, [-1, 0, 0]);
    face("+y", [x0, y1, z0], X, x1 - x0, Z, z1 - z0, [0, 1, 0]);
    face("-y", [x0, y0, z0], X, x1 - x0, Z, z1 - z0, [0, -1, 0]);
    if (z1 < height - 0.001) face("top", [x0, y0, z1], X, x1 - x0, Y, y1 - y0, [0, 0, 1]);
    if (z0 > 0.001) face("bottom", [x0, y0, z0], X, x1 - x0, Y, y1 - y0, [0, 0, -1]);
  }
  const look = ([pattern, color]: [Pattern, string]): Look => ({ pattern, color });
  const trim = (color: string, brightness = 0.9): Look => ({ pattern: "plain", color, flat: brightness }); // small parts: not worth baking
  // names of a wall's two faces and two ends, as box faces
  const sideFaces = (wall: Wall): { plus: Face; minus: Face; start: Face; end: Face } =>
    wall.axis === "x" ? { plus: "+y", minus: "-y", start: "-x", end: "+x" } : { plus: "+x", minus: "-x", start: "-y", end: "+y" };
  // a thin slab across the wall (jambs, mullions, door leaves, glass)
  const across = (wall: Wall, span: number[], z: number[], thickness: number, part: Look) => box(wallRect(wall, span as [number, number], thickness), z, part);

  // floors and ceilings: a grid that lines up with the room's corners and gets finer near walls
  for (const space of plan.spaces) {
    if (!isWalkable(space)) continue;
    const axisTicks = (axis: 0 | 1) => {
      const corners = [...new Set(space.polygon.map((p) => p[axis]))].sort((a, b) => a - b);
      const [lo, hi] = [corners[0], corners[corners.length - 1]];
      const marks = new Set<number>();
      for (const c of corners) for (const off of [0, 0.07, 0.2, -0.07, -0.2]) if (c + off >= lo && c + off <= hi) marks.add(Math.round((c + off) * 1000) / 1000);
      const sorted = [...marks].sort((a, b) => a - b);
      const out: number[] = [];
      sorted.forEach((value, i) => {
        out.push(value);
        const gap = (sorted[i + 1] ?? value) - value;
        const steps = Math.ceil(gap / 0.4);
        for (let k = 1; k < steps; k++) out.push(value + (gap * k) / steps);
      });
      return out;
    };
    const [xs, ys] = [axisTicks(0), axisTicks(1)];
    const top = space.ceilingHeight ?? height;
    for (const [z, n, surface] of [
      [0, [0, 0, 1], look(floorPattern[space.kind])],
      [top, [0, 0, -1], look(["plain", space.kind === "bathroom" ? "#e9e9e6" : "#f8f7f3"])],
    ] as [number, Vec3, Look][]) {
      const target = batch(surface.pattern);
      const tint = colorOf(surface.color);
      const index = new Map<number, number>(); // grid corner -> vertex, made when first used
      const vertex = (i: number, j: number) => {
        const key = j * xs.length + i;
        if (!index.has(key)) {
          const brightness = light([xs[i], ys[j], z], n);
          index.set(key, target.positions.length / 3);
          target.positions.push(xs[i], z, -ys[j]);
          target.normals.push(0, n[2], 0);
          target.uvs.push(xs[i], ys[j]);
          target.colors.push(tint.r * brightness, tint.g * brightness, tint.b * brightness);
          vertexCount++;
        }
        return index.get(key)!;
      };
      for (let j = 0; j < ys.length - 1; j++)
        for (let i = 0; i < xs.length - 1; i++) {
          if (!insidePolygon(space.polygon, (xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2)) continue;
          const [a, b, c, d] = [vertex(i, j), vertex(i + 1, j), vertex(i, j + 1), vertex(i + 1, j + 1)];
          if (n[2] > 0) target.indices.push(a, b, c, b, d, c);
          else target.indices.push(a, c, b, b, c, d);
        }
    }
  }

  // walls
  for (const { wall, span, startsSpan, endsSpan } of pieces) {
    const faces = sideFaces(wall);
    const skip: Face[] = [];
    if (!startsSpan) skip.push(faces.start); // cut faces between two pieces of the same wall are never seen
    if (!endsSpan) skip.push(faces.end);
    box(wallRect(wall, span), [0, height], look(PAINT), { looks: { [faces.plus]: look(finish(wall, span, 1)), [faces.minus]: look(finish(wall, span, -1)) }, skip });
    for (const side of [1, -1] as const) {
      const kind = facing(wall, span, side)?.kind;
      if (kind !== "living" && kind !== "bedroom") continue;
      const face = wall.at + side * (wall.thickness / 2 + 0.006);
      box(wall.axis === "x" ? [span[0], face - 0.006, span[1], face + 0.006] : [face - 0.006, span[0], face + 0.006, span[1]], [0, 0.07], trim("#3d2b22", 0.8));
    }
  }

  const labels: THREE.Sprite[] = [];
  function fillOpening(wall: Wall, o: Opening) {
    const [a, b] = o.span;
    const sill = o.sill ?? 0;
    const head = o.head ?? 2.05;
    const t = wall.thickness;
    const frame = trim(DOOR_FRAME_COLOR, 0.92);
    const bronze = trim(BRONZE, 0.85);
    if (o.kind === "door") {
      across(wall, [a, a + 0.045], [0, head], t + 0.04, frame);
      across(wall, [b - 0.045, b], [0, head], t + 0.04, frame);
      across(wall, [a, b], [head - 0.045, head], t + 0.04, frame);
      const wood = (color: string): Look => ({ pattern: "wood", color, flat: 0.92, upright: true });
      const knob = (along: number, off: number) => {
        const size = 0.035;
        box(wall.axis === "x" ? [along - size, off - size, along + size, off + size] : [off - size, along - size, off + size, along + size], [0.97, 1.04], trim("#b59a55", 1));
      };
      if (o.state === "closed") {
        across(wall, [a + 0.045, b - 0.045], [0, head - 0.045], 0.045, wood(o.color ?? "#b98a52"));
        for (const side of [1, -1]) {
          knob(b - 0.14, wall.at + side * 0.05);
          if (o.name) {
            const label = labelSprite(o.name, "rgba(34,37,42,.82)", "#fff");
            const labelOff = wall.at + side * (t / 2 + 0.05);
            label.position.set(wall.axis === "x" ? (a + b) / 2 : labelOff, 1.5, -(wall.axis === "x" ? labelOff : (a + b) / 2));
            labels.push(label);
          }
        }
      }
      const leaf = leafRect(wall, o);
      if (leaf && o.leaf) {
        box(leaf, [0.01, head - 0.05], { pattern: "wood", color: o.leaf.color ?? "#b98a52", upright: true });
        if (o.leaf.open !== 180) {
          // the knob near the free edge, on both faces of the leaf
          const hinge = o.span[o.leaf.hinge];
          const free = wall.at + o.leaf.into * (t / 2 + (b - a) - 0.2);
          for (const off of [0.05, -0.05]) {
            const alongLeaf = hinge + (o.leaf.hinge === 0 ? 0.065 : -0.065) + off;
            box(wall.axis === "x" ? [alongLeaf - 0.03, free - 0.03, alongLeaf + 0.03, free + 0.03] : [free - 0.03, alongLeaf - 0.03, free + 0.03, alongLeaf + 0.03], [0.97, 1.03], trim("#b59a55", 1));
          }
        }
      }
    } else if (o.kind === "window") {
      across(wall, [a, b], [sill, head], 0.012, { pattern: "night-glass", color: "#ffffff", flat: 1 });
      for (const span of [[a, a + 0.045], [b - 0.045, b], [(a + b) / 2 - 0.025, (a + b) / 2 + 0.025]]) across(wall, span, [sill, head], 0.07, bronze);
      for (const z of [[sill, sill + 0.045], [head - 0.045, head], [sill + (head - sill) * 0.36, sill + (head - sill) * 0.36 + 0.035]]) across(wall, [a, b], z, 0.07, bronze);
    } else if (o.kind === "sliding-door") {
      // sliding panels up to the header bar, a strip of fixed glass above it
      const header = Math.min(head - 0.28, 2.02);
      across(wall, [a, b], [header, header + 0.07], 0.09, bronze);
      across(wall, [a, b], [head - 0.05, head], 0.09, bronze);
      for (const end of [[a, a + 0.05], [b - 0.05, b]]) across(wall, end, [0, head], 0.09, bronze);
      across(wall, [a, b], [header + 0.07, head - 0.05], 0.014, { pattern: "frosted-glass", color: "#ffffff", flat: 1 });
      const lights = Math.max(2, Math.round((b - a) / 0.8));
      for (let i = 1; i < lights; i++) {
        const x = a + ((b - a) * i) / lights;
        across(wall, [x - 0.02, x + 0.02], [header + 0.07, head - 0.05], 0.05, bronze);
      }
      for (const [from, to] of minusSpans(o.span, o.openSpan ? [o.openSpan] : [])) {
        across(wall, [from, to], [0, header], 0.014, { pattern: "frosted-glass", color: "#ffffff", flat: 1 });
        const panels = Math.max(1, Math.round((to - from) / 0.65));
        for (let i = 0; i <= panels; i++) {
          const x = from + ((to - from) * i) / panels;
          across(wall, [x - 0.022, x + 0.022], [0, header], 0.05, bronze);
        }
        across(wall, [from, to], [0.95, 0.99], 0.05, bronze);
        across(wall, [from, to], [0, 0.06], 0.05, bronze);
      }
    } else {
      // window grille over a balcony parapet: horizontal bars and a few uprights
      const steel = trim("#b4b7b8", 0.9);
      for (let z = sill + 0.1; z < head - 0.02; z += 0.13) across(wall, [a, b], [z, z + 0.018], 0.018, steel);
      const uprights = Math.max(2, Math.round((b - a) / 0.85));
      for (let i = 0; i <= uprights; i++) {
        const x = a + ((b - a) * i) / uprights;
        across(wall, [x - 0.012, x + 0.012], [sill, head], 0.03, steel);
      }
    }
  }
  for (const wall of plan.walls) {
    const faces = sideFaces(wall);
    for (const o of wall.openings ?? []) {
      const looks = { [faces.plus]: look(finish(wall, o.span, 1)), [faces.minus]: look(finish(wall, o.span, -1)) };
      const skip = [faces.start, faces.end]; // these touch the wall on both sides
      if ((o.sill ?? 0) > 0) box(wallRect(wall, o.span), [0, o.sill!], look(PAINT), { looks, skip });
      const head = o.head ?? 2.05;
      if (head < height) box(wallRect(wall, o.span), [head, height], look(PAINT), { looks, skip });
      fillOpening(wall, o);
    }
  }

  for (const beam of plan.beams ?? []) {
    const [lo, hi] = [beam.at - beam.width / 2, beam.at + beam.width / 2];
    box(beam.axis === "x" ? [beam.span[0], lo, beam.span[1], hi] : [lo, beam.span[0], hi, beam.span[1]], [height - beam.drop, height], look(PAINT));
  }

  for (const item of plan.furniture)
    for (const part of item.boxes) {
      if (part.glass) box(part.box, part.z, { pattern: "glass", color: part.color, flat: 1 });
      else {
        const tall = part.z[1] - part.z[0] > Math.max(part.box[2] - part.box[0], part.box[3] - part.box[1]);
        box(part.box, part.z, { pattern: part.material ?? "plain", color: part.color, upright: part.material === "wood" && tall }); // grain runs up tall pieces
      }
    }

  // --- meshes ---
  const mapOf: Partial<Record<Pattern, () => THREE.Texture>> = {
    wood: woodTexture,
    laminate: laminateTexture,
    "kitchen-tile": () => tileTexture("#f1eee2", "#bdb7a8", 2, 0.4),
    "balcony-tile": () => tileTexture("#f6f5f1", "#d9d6ce", 8, 0.4),
    "bathroom-tile": () => tileTexture("#c9cdce", "#b3b8ba", 2, 1.2),
    mosaic: mosaicTexture,
    plaid: plaidTexture,
    fabric: fabricTexture,
    "patterned-tile": patternedTileTexture,
    "frosted-glass": () => tileTexture("#dfe6e8", "#c3ccd0", 16, 0.4), // reeded glass
  };
  const see_through: Partial<Record<Pattern, { color: string; opacity: number }>> = {
    glass: { color: "#ffffff", opacity: 0.3 },
    "frosted-glass": { color: "#c3c9c8", opacity: 0.9 }, // lit from the room side, dark behind it at night
    "night-glass": { color: "#39424a", opacity: 0.86 },
  };
  const solids: THREE.Object3D[] = [];
  for (const [pattern, data] of batches) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.Float32BufferAttribute(data.positions, 3));
    geometry.setAttribute("normal", new THREE.Float32BufferAttribute(data.normals, 3));
    geometry.setAttribute("uv", new THREE.Float32BufferAttribute(data.uvs, 2));
    geometry.setAttribute("color", new THREE.Float32BufferAttribute(data.colors, 3));
    geometry.setIndex(data.indices);
    const glass = see_through[pattern];
    const material = new THREE.MeshBasicMaterial({
      vertexColors: true,
      map: mapOf[pattern]?.() ?? null,
      ...(glass ? { color: glass.color, transparent: true, opacity: glass.opacity, depthWrite: false, side: THREE.DoubleSide } : {}),
    });
    material.name = pattern;
    const mesh = new THREE.Mesh(geometry, material);
    mesh.name = pattern;
    if (glass) mesh.renderOrder = 1;
    scene.add(mesh);
    if (pattern !== "glass") solids.push(mesh);
  }

  // ceiling lamps: glowing discs
  const lampSpaces = plan.spaces.filter(lit);
  const lamps = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.19, 0.21, 0.07, 28), new THREE.MeshBasicMaterial({ color: "#fffdf2" }), lampSpaces.length);
  lampSpaces.forEach((space, i) => {
    const at = lampAt(space);
    lamps.setMatrixAt(i, new THREE.Matrix4().makeTranslation(at[0], at[2] + 0.065, -at[1]));
  });
  scene.add(lamps);
  for (const label of labels) scene.add(label);

  const markTexture = cameraMarkTexture();
  const marks = plan.photos.map((photo, index) => {
    // the same size on screen at any distance, so far ones stay tappable on a phone
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: markTexture, transparent: true, sizeAttenuation: false }));
    sprite.scale.setScalar(0.085);
    const at = photo.camera?.position ?? [photo.at[0], photo.at[1], 1.05];
    sprite.position.set(at[0], 1.05, -at[1]);
    sprite.userData.photo = index;
    sprite.layers.set(OVERLAY_LAYER);
    scene.add(sprite);
    return sprite;
  });

  const ring = new THREE.Mesh(
    new THREE.RingGeometry(0.16, 0.22, 40).rotateX(-Math.PI / 2),
    new THREE.MeshBasicMaterial({ color: "#4263eb", transparent: true, opacity: 0.85, depthTest: false }),
  );
  ring.visible = false;
  ring.renderOrder = 2;
  ring.layers.set(OVERLAY_LAYER);
  scene.add(ring);

  return { scene, solids, marks, ring, vertexCount, bakeMilliseconds: performance.now() - started };
}
