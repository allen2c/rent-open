// Listing data and the rules on top of it: which criteria a listing fails or
// leaves unknown, how they read, and which posts are the same flat.
// No DOM here; src/listings.ts renders it.
import L from "leaflet";
import { config, criteria, people, type WatchArea } from "./config";
import { t } from "./i18n";

// Every <instance>/data/listings/<source>/<id>.json, bundled at build time (none is fine).
const files = import.meta.glob("@instance-data/listings/*/*.json", { eager: true, import: "default" });
export type Listing = any;
export const listings: Listing[] = Object.values(files).filter((l: any) => l?.listingStatus === "active" && l.criteria);
// Left out of the listings tab, not just marked "not a fit", when the photo check is
// confident that the bed shares one space with the living room (bedPlacement is set only
// at high confidence) or that there is a window air conditioner (hasWindowAc is only true
// when confident), and the criteria ask for that. Bookmarked ones stay in the bookmarks tab.
export const surelyRejected = (l: Listing) =>
  (Boolean(criteria.requireSeparateBedroom) && l.bedPlacement === "open-space") ||
  (Boolean(criteria.rejectWindowAirConditioner) && l.hasWindowAc === true);

const escapeHtml = (s: unknown) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
// people in config order, names ready for HTML
export const PEOPLE = people.map((p) => ({ id: p.id, name: escapeHtml(p.name) }));
export const commuteOf = (l: Listing, personId: string): number | null => {
  const minutes = l.commute?.[personId];
  return typeof minutes === "number" ? minutes : null;
};

// Areas whose listings the listings tab shows even when they fail the criteria, to see
// the going rate there (config.json `watchAreas`).
export const WATCH_AREAS: WatchArea[] = config.watchAreas;
const watchAreaById = new Map<string, WatchArea | null>();
export function watchAreaOf(l: Listing): WatchArea | null {
  if (!watchAreaById.has(l.id))
    watchAreaById.set(
      l.id,
      (l.location &&
        WATCH_AREAS.find((area) =>
          area.stations.some((s) => L.latLng(s.lat, s.lng).distanceTo([l.location.lat, l.location.lng]) <= area.radiusMeters),
        )) ||
        null,
    );
  return watchAreaById.get(l.id)!;
}

// The sites' legal-use field often only says "見其他登記事項" (see the other registered
// items): the real use has to be read on the title deed.
export const legalUseUnclear = (legalUse: string) => legalUse.startsWith("見");

export const sourceName = (source: string) => t.sourceNames[source] ?? source;
export const unitKindLabel = (kind: string) => t.unitKinds[kind] ?? kind;
export const UNIT_KINDS = ["whole-unit", "independent-suite", "shared-suite", "room"];

// --- criteria text, built from config.json `criteria` (a criterion that is off has no text) ---
const maxMinutes = criteria.maxCommuteMinutesEachPerson ?? null;
const minArea = criteria.minAreaPing ?? null;
const minAreaDuplex =
  criteria.minAreaPingDuplex != null && criteria.minAreaPingDuplex !== minArea ? criteria.minAreaPingDuplex : null;
const maxTotal = criteria.maxMonthlyTotalTwd ?? null;
const acceptedKinds = criteria.acceptedUnitKinds ?? [];
const rejectedKinds = acceptedKinds.length ? UNIT_KINDS.filter((k) => !acceptedKinds.includes(k)) : [];
const excludedTypes = criteria.excludeBuildingTypes ?? [];
const COMMUTE_REVIEW_MARGIN = 5; // collector criteria.py COMMUTE_REVIEW_MARGIN_MINUTES

function explanation(): string {
  const items: string[] = [];
  if (maxMinutes != null && PEOPLE.length)
    items.push(PEOPLE.length === 1 ? t.criteria.commute(PEOPLE[0].name, maxMinutes) : t.explain.commuteEach(maxMinutes, PEOPLE.length));
  if (acceptedKinds.length) items.push(t.explain.unitKinds(acceptedKinds.map(unitKindLabel), rejectedKinds.map(unitKindLabel)));
  const features = (["elevator", "balcony", "kitchen"] as const).filter(
    (f) => criteria[f === "elevator" ? "requireElevator" : f === "balcony" ? "requireBalcony" : "requireKitchen"],
  );
  if (features.length) items.push(t.explain.has(features.map((f) => t.explain.features[f])));
  if (criteria.requireSeparateBedroom) items.push(t.explain.separateBedroom);
  if (minArea != null) items.push(t.explain.area(minArea, minAreaDuplex));
  if (maxTotal != null) items.push(t.explain.totalPrice(t.priceLimit(maxTotal)));
  if (criteria.rejectWindowAirConditioner) items.push(t.explain.noWindowAc);
  items.push(t.explain.exclusions(excludedTypes.map((type) => t.criteria.excluded[type]?.noun ?? type)));
  if (criteria.occupants?.count || criteria.occupants?.genders?.length) items.push(t.explain.occupancy);
  const example = features.includes("balcony") ? t.explain.features.balcony : features.length ? t.explain.features[features[0]] : null;
  const range = maxMinutes != null && PEOPLE.length ? `${maxMinutes}–${maxMinutes + COMMUTE_REVIEW_MARGIN}` : null;
  return `
  <p>${t.explain.intro}</p>
  <ul>${items.map((item) => `<li>${item}</li>`).join("")}</ul>
  ${t.explain.unknown(example, range)}`;
}
export const CRITERIA_EXPLANATION = explanation();

const c = t.criteria;
const CRITERIA_LABELS: Record<string, string> = {
  "unit-kind": c.unitKind,
  elevator: c.elevator,
  balcony: c.balcony,
  kitchen: c.kitchen,
  "separate-bedroom": c.separateBedroom,
  "no-window-ac": c.noWindowAc,
  area: minArea != null ? c.area(minArea, minAreaDuplex) : c.areaUnknown,
  "total-monthly-price": maxTotal != null ? c.totalPrice(t.priceLimit(maxTotal)) : c.priceCheck,
  "residential-use": c.residentialUse,
  "price-check": c.priceCheck,
  occupancy: c.occupancy,
};
// How a criterion reads when it failed ("Storefront") or is unknown ("Whether it is a storefront").
const FAILED_LABELS: Record<string, string> = {
  "unit-kind": c.unitKindFail(rejectedKinds.map(unitKindLabel)),
  elevator: c.elevatorFail,
  balcony: c.balconyFail,
  kitchen: c.kitchenFail,
  "separate-bedroom": c.separateBedroomFail,
  "no-window-ac": c.noWindowAcFail,
  ...(minArea != null ? { area: c.areaFail(minArea, minAreaDuplex) } : {}),
  ...(maxTotal != null ? { "total-monthly-price": c.totalPriceFail(t.priceLimit(maxTotal)) } : {}),
};
const UNKNOWN_LABELS: Record<string, string> = {
  "unit-kind": c.unitKindUnknown,
  "separate-bedroom": c.separateBedroomUnknown,
  area: c.areaUnknown,
  "residential-use": c.residentialUseUnknown,
  "price-check": c.priceCheckUnknown,
  occupancy: c.occupancyUnknown,
};
for (const [type, text] of Object.entries(c.excluded)) {
  CRITERIA_LABELS[`not-${type}`] = text.label;
  FAILED_LABELS[`not-${type}`] = text.fail;
  UNKNOWN_LABELS[`not-${type}`] = text.unknown;
}
for (const person of PEOPLE) {
  const code = `commute-${person.id}`;
  CRITERIA_LABELS[code] = maxMinutes != null ? c.commute(person.name, maxMinutes) : t.sortPerson(person.name);
  if (maxMinutes != null) FAILED_LABELS[code] = c.commuteFail(person.name, maxMinutes);
  UNKNOWN_LABELS[code] = c.commuteUnknown(person.name);
}
export const criterionLabel = (name: string, kind: "fail" | "unknown") =>
  (kind === "fail" ? FAILED_LABELS[name] : UNKNOWN_LABELS[name]) ?? CRITERIA_LABELS[name] ?? escapeHtml(name);

export type Status = "pass" | "unknown" | "fail";
export const ownStatus = (l: Listing): Status =>
  l.criteria.passes ? "pass" : l.criteria.failed.length ? "fail" : "unknown";

// The same flat is often posted several times (agents, reposts), with small
// differences in how the size or building height is written. Two listings are
// the same flat when they share the floor, have a close price (total or rent
// within 1% or 200 NTD), lie within DUPLICATE_METERS and also match on building
// height, rooms and area (within 0.1 ping, closest pair of stated areas). When exactly one of those last four
// differs (area within 8%, distance within 1 km) they are "possibly" the same
// flat and are grouped too, labelled as such. The representative has the most
// photos. When the posts disagree on the listing's own conditions (not the
// commute, which only differs by map pin), the group is "to confirm" so a failing
// post is never hidden behind a passing one.
export const DUPLICATE_METERS = 300;
const closeEnough = (a: number | null, b: number | null, tolerance: number) =>
  a != null && b != null && Math.abs(a - b) <= tolerance;
const pricesClose = (a: number | null, b: number | null) =>
  closeEnough(a, b, Math.max(200, Math.max(a ?? 0, b ?? 0) * 0.01));
// Sites state different areas (usable ping, or the title-deed area with a breakdown):
// compare every area a post states and use the closest pair.
const AREA_KEYS = ["indoorPing", "buildingPingExcludingCommon", "rentedPing"];
const areasOf = (l: Listing): number[] =>
  [l.areaPing, ...AREA_KEYS.map((k) => l.areaBreakdown?.[k])].filter((v): v is number => typeof v === "number" && v > 0);
function areaGap(a: Listing, b: Listing): { gap: number; larger: number } | null {
  let best: { gap: number; larger: number } | null = null;
  for (const x of areasOf(a))
    for (const y of areasOf(b))
      if (!best || Math.abs(x - y) < best.gap) best = { gap: Math.abs(x - y), larger: Math.max(x, y) };
  return best;
}
function flatMatch(a: Listing, b: Listing): "same" | "possible" | null {
  if (!a.location || !b.location || a.floor !== b.floor) return null;
  if (!pricesClose(a.totalMonthlyTwd, b.totalMonthlyTwd) && !pricesClose(a.rentTwd, b.rentTwd)) return null;
  const meters = L.latLng(a.location.lat, a.location.lng).distanceTo([b.location.lat, b.location.lng]);
  const area = areaGap(a, b);
  if (meters > 1000 || !area || area.gap > area.larger * 0.08) return null;
  const differences = [
    a.totalFloors !== b.totalFloors,
    a.rooms !== b.rooms,
    area.gap > 0.1,
    meters > DUPLICATE_METERS,
  ].filter(Boolean).length;
  return differences === 0 ? "same" : differences === 1 ? "possible" : null;
}
export const groupOf = new Map<string, Listing[]>(); // id -> group, representative first
export const possibleGroups = new Set<Listing[]>(); // groups joined by a one-difference match
{
  const parent = new Map<string, string>(listings.map((l) => [l.id, l.id]));
  const find = (id: string): string => (parent.get(id) === id ? id : find(parent.get(id)!));
  const possibleIds = new Set<string>();
  const byFloor = new Map<unknown, Listing[]>();
  for (const l of listings) byFloor.set(l.floor, [...(byFloor.get(l.floor) ?? []), l]);
  for (const floor of byFloor.values())
    for (let i = 0; i < floor.length; i++)
      for (let j = i + 1; j < floor.length; j++) {
        const match = flatMatch(floor[i], floor[j]);
        if (!match) continue;
        parent.set(find(floor[j].id), find(floor[i].id));
        if (match === "possible") possibleIds.add(floor[i].id);
      }
  const groups = new Map<string, Listing[]>();
  for (const l of listings) groups.set(find(l.id), [...(groups.get(find(l.id)) ?? []), l]);
  for (const group of groups.values()) {
    group.sort((a, b) => b.photos.length - a.photos.length);
    for (const l of group) groupOf.set(l.id, group);
    if (group.some((l) => possibleIds.has(l.id))) possibleGroups.add(group);
  }
}
export const isRepresentative = (l: Listing) => groupOf.get(l.id)![0] === l;
export const othersOf = (l: Listing) => (isRepresentative(l) ? groupOf.get(l.id)!.slice(1) : []);
const isCommute = (name: string) => name.startsWith("commute-");
const conditionsKey = (l: Listing) =>
  [...l.criteria.failed.map((n: string) => `x${n}`), ...l.criteria.unknown.map((n: string) => `?${n}`)]
    .filter((n) => !isCommute(n.slice(1)))
    .sort()
    .join(",");
export const postsDisagree = (l: Listing) =>
  isRepresentative(l) && new Set(groupOf.get(l.id)!.map(conditionsKey)).size > 1;
export const statusOf = (l: Listing): Status => (postsDisagree(l) ? "unknown" : ownStatus(l));
export const STATUS_RANK: Record<Status, number> = { pass: 0, unknown: 1, fail: 2 };
// Status palette: reserved for criteria state, always shown with a text label too.
export const STATUS_COLORS: Record<Status, string> = { pass: "#0f8a3c", unknown: "#e08a00", fail: "#8d8d8a" };
export const STATUS_LABELS: Record<Status, string> = t.status;
// the longest commute among the people (999 when someone's is unknown)
export const worstCommute = (l: Listing) =>
  PEOPLE.length ? Math.max(...PEOPLE.map((p) => commuteOf(l, p.id) ?? 999)) : 999;
