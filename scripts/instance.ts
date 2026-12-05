// Where this search's settings and data live, shared by the Node scripts.
// RENT_OPEN_INSTANCE_DIR (default: the repo root) holds config.json, .env and data/.
import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const REPO_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "..");
export const INSTANCE_DIR = resolve(process.env.RENT_OPEN_INSTANCE_DIR || REPO_DIR);
export const DATA_DIR = resolve(INSTANCE_DIR, "data");

/** config.json in the instance, or the repo's example until you make your own. */
export function configPath(): string {
  const own = resolve(INSTANCE_DIR, "config.json");
  return existsSync(own) ? own : resolve(REPO_DIR, "config.example.json");
}

export type LatLng = { lat: number; lng: number };
export type Person = { id: string; name: string; destination: { label: string; address?: string; location?: LatLng } };
export type Config = {
  locale: string;
  region: { city: string; districts: string[]; timezone: string };
  map: {
    center: LatLng;
    zoom: number;
    commuteGrid: { bounds: { south: number; north: number; west: number; east: number }; stepMeters: number };
  };
  people: Person[];
  places: { id: string; label: string; address?: string; location?: LatLng }[];
  commute: { arrival: { weekday: string; time: string } };
  [key: string]: unknown;
};

export function readConfig(): Config {
  return JSON.parse(readFileSync(configPath(), "utf8"));
}

/** Loads <instance>/.env into process.env without overriding what is already set. */
export function loadEnv(): void {
  const path = resolve(INSTANCE_DIR, ".env");
  if (!existsSync(path)) return;
  for (const raw of readFileSync(path, "utf8").split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const at = line.indexOf("=");
    const key = line.slice(0, at).trim();
    process.env[key] ??= line.slice(at + 1).trim().replace(/^["']|["']$/g, "");
  }
}

const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

/** Minutes the zone is ahead of UTC at `instant`. */
function zoneOffsetMinutes(timeZone: string, instant: Date): number {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", { timeZone, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" })
      .formatToParts(instant)
      .map((p) => [p.type, p.value]),
  );
  const asUtc = Date.UTC(+parts.year, +parts.month - 1, +parts.day, +parts.hour, +parts.minute, +parts.second);
  return Math.round((asUtc - instant.getTime()) / 60000);
}

/** The next `weekday` at `time` (HH:MM) in `timeZone`, at least a day ahead, as an ISO instant. */
export function nextLocalTime(weekday: string, time: string, timeZone: string, now = new Date()): string {
  const day = WEEKDAYS.indexOf(weekday);
  if (day < 0) throw new Error(`commute.arrival.weekday must be one of ${WEEKDAYS.join(", ")}`);
  const [hour, minute] = time.split(":").map(Number);
  const localNow = new Date(now.getTime() + zoneOffsetMinutes(timeZone, now) * 60000);
  const daysAhead = (day - localNow.getUTCDay() + 7) % 7 || 7;
  const wallClock = Date.UTC(localNow.getUTCFullYear(), localNow.getUTCMonth(), localNow.getUTCDate() + daysAhead, hour, minute);
  // the offset at the target instant (daylight saving may differ from today's)
  const guess = new Date(wallClock - zoneOffsetMinutes(timeZone, new Date(wallClock)) * 60000);
  return new Date(wallClock - zoneOffsetMinutes(timeZone, guess) * 60000).toISOString();
}
