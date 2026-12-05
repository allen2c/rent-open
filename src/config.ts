// The search settings (config.json in the instance directory; see config.example.json).
// Every part is optional here: a missing value means "not set", never a crash.
import rawConfig from "@config";

export type LatLng = { lat: number; lng: number };
export type Locale = "en" | "zh-TW";
export type Person = {
  id: string;
  name: string;
  destination?: { label?: string; address?: string; location?: LatLng | null };
};
export type Place = { id: string; label: string; address?: string; location?: LatLng | null };
export type WatchArea = {
  name: string;
  radiusMeters: number;
  stations: { name: string; lat: number; lng: number }[];
  note?: string;
};
export type Criteria = {
  maxCommuteMinutesEachPerson?: number | null;
  acceptedUnitKinds?: string[] | null;
  requireElevator?: boolean | null;
  requireBalcony?: boolean | null;
  requireKitchen?: boolean | null;
  requireSeparateBedroom?: boolean | null;
  rejectWindowAirConditioner?: boolean | null;
  maxMonthlyTotalTwd?: number | null;
  minAreaPing?: number | null;
  minAreaPingDuplex?: number | null;
  excludeBuildingTypes?: string[] | null;
  occupants?: { count?: number | null; genders?: string[] | null } | null;
};
export type AppConfig = {
  locale: Locale;
  map: { center: LatLng; zoom: number };
  people: Person[];
  places: Place[];
  commute: { arrival?: { weekday?: string; time?: string } };
  criteria: Criteria;
  watchAreas: WatchArea[];
};

const raw = (rawConfig ?? {}) as any;
const isLatLng = (v: any): v is LatLng => v != null && Number.isFinite(v.lat) && Number.isFinite(v.lng);

// Without a map center: the middle of the commute grid bounds, else the first destination.
function mapCenter(): LatLng {
  if (isLatLng(raw.map?.center)) return raw.map.center;
  const b = raw.map?.commuteGrid?.bounds;
  if (b && [b.south, b.north, b.west, b.east].every(Number.isFinite))
    return { lat: (b.south + b.north) / 2, lng: (b.west + b.east) / 2 };
  const destination = (raw.people ?? []).map((p: any) => p?.destination?.location).find(isLatLng);
  return destination ?? { lat: 0, lng: 0 };
}

export const config: AppConfig = {
  locale: raw.locale === "zh-TW" ? "zh-TW" : "en",
  map: { center: mapCenter(), zoom: Number.isFinite(raw.map?.zoom) ? raw.map.zoom : 12 },
  people: (Array.isArray(raw.people) ? raw.people : [])
    .filter((p: any) => p && typeof p.id === "string")
    .map((p: any) => ({ ...p, name: String(p.name ?? p.id) })),
  places: (Array.isArray(raw.places) ? raw.places : []).filter((p: any) => p && typeof p.id === "string"),
  commute: raw.commute ?? {},
  criteria: raw.criteria ?? {},
  watchAreas: (Array.isArray(raw.watchAreas) ? raw.watchAreas : []).filter(
    (a: any) => a && Number.isFinite(a.radiusMeters) && Array.isArray(a.stations),
  ),
};

export const people = config.people;
export const criteria = config.criteria;
export { isLatLng };
