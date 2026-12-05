// Transit commute minutes from a grid of candidate home points to each
// person's destination (config.json people[].destination), via Google Routes
// API computeRouteMatrix (TRANSIT). Grid bounds and spacing: config.json
// map.commuteGrid; arrival time: config.json commute.arrival in region.timezone.
//
// Cost control:
//   --max-elements N   hard cap on billable elements this run (required)
//   MONTHLY_ELEMENT_CAP keeps the month under Google's free tier
// Resumable: points already in <instance>/data/commute-grid.json are never re-fetched;
// a person added to config.json later is fetched for every point on the next runs.
//
// Usage: npm run build-commute-grid -- --max-elements 2000
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { recordUsage, requireApiKey, usedThisMonth } from "./google-maps-budget.ts";
import { DATA_DIR, loadEnv, nextLocalTime, readConfig } from "./instance.ts";

const SKU = "routes-compute-route-matrix-transit";
const MONTHLY_ELEMENT_CAP = 9000; // free tier is 10,000 / month; keep a margin
// Large TRANSIT batches return per-element "code 13 Internal Error"; keep them small.
const ORIGINS_PER_REQUEST = 5;

const GRID_PATH = resolve(DATA_DIR, "commute-grid.json");

loadEnv();
const config = readConfig();
const { weekday, time } = config.commute.arrival;
const GRID_CONFIG = {
  bounds: config.map.commuteGrid.bounds,
  stepMeters: config.map.commuteGrid.stepMeters,
  arrivalLocalTime: `${weekday} ${time} ${config.region.timezone}`,
};

type Minutes = number | null; // null = no transit route found
type Origin = {
  id: string;
  lat: number;
  lng: number;
  row?: number;
  column?: number;
  minutes?: Record<string, Minutes>;
  arrivalTime?: string;
};

const maxElementsIndex = process.argv.indexOf("--max-elements");
if (maxElementsIndex < 0) throw new Error("pass --max-elements N to cap spending");
const maxElements = Number(process.argv[maxElementsIndex + 1]);

const destinations = config.people.map((person) => {
  const location = person.destination.location;
  if (!location) throw new Error(`people "${person.id}": destination.location missing (npm run geocode-places fills it)`);
  return { person: person.id, location };
});
// extra map markers (e.g. where you live now) get exact minutes too
const anchors = config.places.filter((place) => place.location);

function buildGridOrigins(): Origin[] {
  const { bounds, stepMeters } = GRID_CONFIG;
  const latStep = stepMeters / 111320;
  const midLat = ((bounds.south + bounds.north) / 2) * (Math.PI / 180);
  const lngStep = stepMeters / (111320 * Math.cos(midLat));
  const origins: Origin[] = [];
  for (let row = 0; bounds.south + row * latStep <= bounds.north; row++) {
    for (let column = 0; bounds.west + column * lngStep <= bounds.east; column++) {
      origins.push({
        id: `row-${row}-column-${column}`,
        row,
        column,
        lat: +(bounds.south + row * latStep).toFixed(6),
        lng: +(bounds.west + column * lngStep).toFixed(6),
      });
    }
  }
  return origins;
}

function sameBounds(a: typeof GRID_CONFIG, b: typeof GRID_CONFIG): boolean {
  return a.stepMeters === b.stepMeters && (["south", "north", "west", "east"] as const).every((k) => a.bounds[k] === b.bounds[k]);
}

function loadState() {
  if (existsSync(GRID_PATH)) {
    const saved = JSON.parse(readFileSync(GRID_PATH, "utf8"));
    if (!sameBounds(saved.config, GRID_CONFIG))
      throw new Error(`${GRID_PATH} was built for other bounds or spacing; move it away to start a new grid`);
    const known = new Set(saved.anchors.map((a: Origin) => a.id));
    for (const place of anchors)
      if (!known.has(place.id)) saved.anchors.push({ id: place.id, lat: place.location!.lat, lng: place.location!.lng });
    saved.config.people = destinations.map((d) => d.person);
    return saved;
  }
  const grid = buildGridOrigins();
  return {
    config: {
      ...GRID_CONFIG,
      rows: Math.max(...grid.map((o) => o.row!)) + 1,
      columns: Math.max(...grid.map((o) => o.column!)) + 1,
      people: destinations.map((d) => d.person),
    },
    anchors: anchors.map((place) => ({ id: place.id, lat: place.location!.lat, lng: place.location!.lng })),
    points: grid,
  };
}

const state = loadState();
mkdirSync(DATA_DIR, { recursive: true });
const save = () => writeFileSync(GRID_PATH, JSON.stringify(state) + "\n");

class QuotaExceeded extends Error {}

async function fetchMatrixWithRetry(origins: Origin[], arrivalTime: string) {
  for (let attempt = 1; ; attempt++) {
    try {
      return await fetchMatrix(origins, arrivalTime);
    } catch (error) {
      if (!(error instanceof QuotaExceeded) || attempt > 3) throw error;
      console.log(`quota exceeded (429), waiting 60s before retry ${attempt}/3`);
      await new Promise((resolve) => setTimeout(resolve, 60_000));
    }
  }
}

async function fetchMatrix(origins: Origin[], arrivalTime: string) {
  const response = await fetch(
    "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix",
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": requireApiKey(),
        "X-Goog-FieldMask": "originIndex,destinationIndex,duration,condition,status",
      },
      body: JSON.stringify({
        origins: origins.map((o) => ({
          waypoint: { location: { latLng: { latitude: o.lat, longitude: o.lng } } },
        })),
        destinations: destinations.map((d) => ({
          waypoint: { location: { latLng: { latitude: d.location.lat, longitude: d.location.lng } } },
        })),
        travelMode: "TRANSIT",
        arrivalTime,
        languageCode: config.locale,
      }),
    },
  );
  if (response.status === 429) throw new QuotaExceeded(await response.text());
  if (!response.ok) throw new Error(`HTTP ${response.status}: ${await response.text()}`);
  recordUsage(SKU, origins.length * destinations.length); // rejected requests are not billed
  return (await response.json()) as any[];
}

const people: string[] = destinations.map((d) => d.person);
const isResolved = (o: Origin) => people.every((person) => o.minutes && person in o.minutes);
const pending: Origin[] = [...state.anchors, ...state.points].filter((o: Origin) => !isResolved(o));
const monthlyRoom = MONTHLY_ELEMENT_CAP - usedThisMonth(SKU);
const elementBudget = Math.min(maxElements, monthlyRoom);
const originBudget = Math.floor(elementBudget / destinations.length);
const todo = pending.slice(0, originBudget);
console.log(
  `pending origins ${pending.length}, this run ${todo.length} ` +
    `(${todo.length * destinations.length} elements; month used ${usedThisMonth(SKU)}/${MONTHLY_ELEMENT_CAP})`,
);

const arrivalTime = nextLocalTime(weekday, time, config.region.timezone);
const startedAt = Date.now();
let failedElements = 0;
for (let offset = 0; offset < todo.length; offset += ORIGINS_PER_REQUEST) {
  const batch = todo.slice(offset, offset + ORIGINS_PER_REQUEST);
  const elements = await fetchMatrixWithRetry(batch, arrivalTime);
  for (const element of elements) {
    // Only trust a definite answer; errored elements stay pending for the next run.
    if (element.condition !== "ROUTE_EXISTS" && element.condition !== "ROUTE_NOT_FOUND") {
      failedElements++;
      continue;
    }
    // proto3 JSON omits fields equal to 0, so a missing index means index 0
    const origin = batch[element.originIndex ?? 0];
    const person = destinations[element.destinationIndex ?? 0].person;
    origin.minutes ??= {};
    origin.minutes[person] =
      element.condition === "ROUTE_EXISTS" ? Math.round(parseInt(element.duration ?? "0") / 60) : null;
    origin.arrivalTime = arrivalTime;
  }
  save(); // checkpoint after every request
  const done = offset + batch.length;
  const secondsPerOrigin = (Date.now() - startedAt) / 1000 / done;
  console.log(
    `${done}/${todo.length} origins, failed elements ${failedElements}, ` +
      `ETA ${Math.ceil((todo.length - done) * secondsPerOrigin)}s`,
  );
}
save();
