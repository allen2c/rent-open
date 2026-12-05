// Ledger of every billable Google Maps Platform call, so spending stays visible
// and capped. Stored in <instance>/data/google-maps-usage.json.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { DATA_DIR } from "./instance.ts";

const LEDGER_PATH = resolve(DATA_DIR, "google-maps-usage.json");

type Ledger = { months: Record<string, Record<string, number>> };

function monthKey(): string {
  return new Date().toISOString().slice(0, 7);
}

function load(): Ledger {
  if (!existsSync(LEDGER_PATH)) return { months: {} };
  return JSON.parse(readFileSync(LEDGER_PATH, "utf8"));
}

export function usedThisMonth(sku: string): number {
  return load().months[monthKey()]?.[sku] ?? 0;
}

export function recordUsage(sku: string, count: number): void {
  const ledger = load();
  const month = (ledger.months[monthKey()] ??= {});
  month[sku] = (month[sku] ?? 0) + count;
  mkdirSync(DATA_DIR, { recursive: true });
  writeFileSync(LEDGER_PATH, JSON.stringify(ledger, null, 2) + "\n");
}

export function requireApiKey(): string {
  const key = process.env.GOOGLE_MAPS_API_KEY;
  if (!key) throw new Error("GOOGLE_MAPS_API_KEY missing: put it in the instance .env");
  return key;
}
