// Fill in the missing `location` of people's destinations and of `places` in
// config.json from their `address`, via the Google Geocoding API.
// Idempotent: entries that already have a location cost nothing on re-run.
// You can skip this entirely by typing lat/lng into config.json yourself.
//
// Usage: npm run geocode-places
import { readFileSync, writeFileSync } from "node:fs";
import { recordUsage, requireApiKey } from "./google-maps-budget.ts";
import { configPath, loadEnv, type LatLng, REPO_DIR } from "./instance.ts";

loadEnv();
const path = configPath();
if (path.startsWith(REPO_DIR) && path.endsWith("config.example.json"))
  throw new Error("no config.json yet: copy config.example.json to config.json (in your instance dir) first");
const config = JSON.parse(readFileSync(path, "utf8"));
const key = requireApiKey();

type Entry = { id: string; address?: string; location?: LatLng };
const entries: Entry[] = [
  ...config.people.map((person: any) => ({ ...person.destination, id: person.id, target: person.destination })),
  ...config.places.map((place: any) => ({ ...place, target: place })),
];

for (const entry of entries as (Entry & { target: Entry })[]) {
  if (entry.location) continue;
  if (!entry.address) {
    console.error(`${entry.id}: no address and no location`);
    continue;
  }
  const url = new URL("https://maps.googleapis.com/maps/api/geocode/json");
  url.searchParams.set("address", entry.address);
  url.searchParams.set("language", config.locale);
  url.searchParams.set("key", key);
  const response = await fetch(url);
  recordUsage("geocoding", 1);
  const body = await response.json();
  if (body.status !== "OK") {
    console.error(`${entry.id}: ${body.status} ${body.error_message ?? ""}`);
    continue;
  }
  const result = body.results[0];
  entry.target.location = { lat: result.geometry.location.lat, lng: result.geometry.location.lng };
  console.log(`${entry.id}: ${result.formatted_address} (${result.geometry.location_type})`);
}

writeFileSync(path, JSON.stringify(config, null, 2) + "\n");
