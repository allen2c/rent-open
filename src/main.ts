import "leaflet/dist/leaflet.css";
import "./style.css";
import L from "leaflet";
import { contours } from "d3-contour";
import { config, isLatLng, people } from "./config";
import { LOCALE_NAMES, locale, setLocale, t } from "./i18n";
import type { Locale } from "./config";
import { mountListings } from "./listings";
import { mountOverlays } from "./overlays";

const escapeHtml = (s: unknown) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

// Every <instance>/data/commute-grid*.json is a selectable source (Google 1 km, r5py 250 m, ...).
// None at all is fine: the map then has no commute bands.
const gridFiles = import.meta.glob("@instance-data/commute-grid*.json", { eager: true, import: "default" });
function sourceLabel(id: string, data: any): string {
  const step = Number(data?.config?.stepMeters);
  if (!Number.isFinite(step)) return id;
  if (id === "commute-grid") return t.gridSourceGoogle(t.meters(step));
  if (id === "commute-grid-r5") return t.gridSourceTimetable(t.meters(step));
  return id;
}
const sources = Object.entries(gridFiles)
  .map(([path, data]) => {
    const id = path.split("/").pop()!.replace(".json", "");
    return { id, label: sourceLabel(id, data), data: data as any };
  })
  .filter((s) => s.data?.config && Array.isArray(s.data.points));

type Minutes = Record<string, number | null> | undefined;
// "everyone" (the longest commute of all) or one person's id
type ModeId = string;

const THRESHOLDS = [15, 30, 45, 60];
// Distinct hues per band (dataviz reference categorical blue/aqua/yellow/magenta),
// validated with validate_palette.js: adjacent CVD ΔE >= 9.1, normal >= 19.6.
// Yellow and magenta are low-contrast on white, so every band also carries a
// text label (legend checkbox, hover tooltip).
const BAND_COLORS: Record<number, string> = { 15: "#2a78d6", 30: "#1baf7a", 45: "#eda100", 60: "#e87ba4" };
const enabledBands = new Set(THRESHOLDS);
const DESTINATION_COLOR = "#1f1f1d";
const PLACE_COLOR = "#7b3fa0";
const UNREACHABLE = 999;
const TOUCH = window.matchMedia("(pointer: coarse)").matches || window.innerWidth <= 600;
const personMinutes = (m: Minutes, id: string) => (typeof m?.[id] === "number" ? (m[id] as number) : UNREACHABLE);

// With one person the "everyone" mode would be the same map, so it is left out.
const MODES: { id: ModeId; label: string; value: (m: Minutes) => number }[] = [
  ...(people.length > 1
    ? [
        {
          id: "everyone",
          label: t.modeEveryone(people.length),
          value: (m: Minutes) => Math.max(...people.map((p) => personMinutes(m, p.id))),
        },
      ]
    : []),
  ...people.map((p) => ({
    id: p.id,
    label: t.modeOnly(escapeHtml(p.name), escapeHtml(p.destination?.label ?? "")),
    value: (m: Minutes) => personMinutes(m, p.id),
  })),
];

const HOME_VIEW: [L.LatLngTuple, number] = [[config.map.center.lat, config.map.center.lng], config.map.zoom];

let activeSource: (typeof sources)[number] | undefined = sources.find((s) => s.id === "commute-grid-r5") ?? sources[0];
let grid: any = null;
let points: any[] = [];
let anchors: any[] = [];
let latStep = 0;
let lngStep = 0;

function loadSource(source: (typeof sources)[number] | undefined) {
  activeSource = source;
  if (!source) return;
  grid = source.data.config;
  points = source.data.points;
  anchors = source.data.anchors ?? [];
  latStep = grid.stepMeters / 111320;
  const midLat = ((grid.bounds.south + grid.bounds.north) / 2) * (Math.PI / 180);
  lngStep = grid.stepMeters / (111320 * Math.cos(midLat));
}
loadSource(activeSource);

// phones: pinch to zoom; the +/- buttons only took map space
const PHONE = window.matchMedia("(max-width: 600px)").matches;
const map = L.map("map", { zoomControl: !PHONE }).setView(...HOME_VIEW);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  attribution: "&copy; OpenStreetMap contributors",
  maxZoom: 19,
  className: "muted-tiles",
}).addTo(map);

// Bands are drawn opaque inside one translucent pane: inner bands cover outer
// ones exactly, so each band shows one flat colour instead of stacked tints.
map.createPane("bands");
map.getPane("bands")!.style.opacity = "0.45";
map.getPane("bands")!.style.zIndex = "350";

const overlays = mountOverlays(map);

// --- commute bands ---------------------------------------------------------

function gridValues(mode: ModeId): number[] {
  const value = MODES.find((m) => m.id === mode)!.value;
  const values = new Array(grid.rows * grid.columns).fill(-UNREACHABLE);
  for (const point of points) {
    // negate so d3 "value >= threshold" regions become "minutes <= N"
    values[point.row * grid.columns + point.column] = -value(point.minutes);
  }
  return values;
}

// d3-contour places sample (x, y) at pixel centre (x + 0.5, y + 0.5)
const toLatLng = ([x, y]: number[]): L.LatLngTuple => [
  grid.bounds.south + (y - 0.5) * latStep,
  grid.bounds.west + (x - 0.5) * lngStep,
];

function bandsLayer(mode: ModeId): L.LayerGroup {
  const group = L.layerGroup();
  if (!grid || !MODES.some((m) => m.id === mode)) return group;
  const generator = contours()
    .size([grid.columns, grid.rows])
    .thresholds(THRESHOLDS.map((t) => -t).sort((a, b) => a - b));
  // d3 returns the widest region (60 min) first, so inner bands paint on top.
  for (const contour of generator(gridValues(mode))) {
    const minutes = -contour.value;
    if (!enabledBands.has(minutes)) continue;
    const latLngs = contour.coordinates.map((polygon) => polygon.map((ring) => ring.map(toLatLng)));
    const polygon = L.polygon(latLngs, {
      pane: "bands",
      color: "#ffffff",
      weight: 1.5,
      opacity: 1,
      fillColor: BAND_COLORS[minutes],
      fillOpacity: 1,
    }).addTo(group);
    // hover labels only with a mouse: on touch they pop up on every tap
    if (!TOUCH) polygon.bindTooltip(t.bandTooltip(minutes), { sticky: true, className: "band-tooltip" });
  }
  return group;
}

let activeMode: ModeId = MODES[0]?.id ?? "";
let activeBands = bandsLayer(activeMode).addTo(map);

function redrawBands() {
  map.removeLayer(activeBands);
  activeBands = bandsLayer(activeMode).addTo(map);
  renderPanel();
}

function setMode(mode: ModeId) {
  activeMode = mode;
  redrawBands();
}

function setSource(id: string) {
  loadSource(sources.find((s) => s.id === id)!);
  redrawBands();
  renderPlaceMarkers();
}

// --- places: each person's destination, plus config.json `places` --------------

const describe = (m: Minutes) =>
  people
    .map((p) => `${escapeHtml(p.name)} ${typeof m?.[p.id] === "number" ? m[p.id] : "—"}`)
    .join(" · ") + ` ${t.minutesUnit}`;

type MapPlace = { id: string; label: string; address?: string; location: { lat: number; lng: number }; destination: boolean; side: "left" | "right" };
const places: MapPlace[] = [
  // labels alternate sides so two destinations close together stay readable
  ...people.flatMap((p, i): MapPlace[] =>
    isLatLng(p.destination?.location)
      ? [
          {
            id: p.id,
            label: p.destination?.label || p.name,
            address: p.destination?.address,
            location: p.destination!.location!,
            destination: true,
            side: i % 2 ? "left" : "right",
          },
        ]
      : [],
  ),
  ...config.places.flatMap((p): MapPlace[] =>
    isLatLng(p.location) ? [{ id: p.id, label: p.label || p.id, address: p.address, location: p.location, destination: false, side: "right" }] : [],
  ),
];

const placeMarkers = L.layerGroup().addTo(map);

function renderPlaceMarkers() {
  placeMarkers.clearLayers();
  for (const place of places) {
    // commute times are estimated from the other places (anchors), not from destinations
    const anchor = place.destination ? undefined : anchors.find((a: any) => a.id === place.id);
    L.circleMarker([place.location.lat, place.location.lng], {
      radius: place.destination ? 9 : 8,
      color: "#fff",
      weight: 2,
      fillColor: place.destination ? DESTINATION_COLOR : PLACE_COLOR,
      fillOpacity: 1,
    })
      .bindTooltip(escapeHtml(place.label), {
        permanent: true,
        direction: place.side,
        offset: [place.side === "left" ? -10 : 10, 0],
      })
      .bindPopup(
        `<b>${escapeHtml(place.label)}</b>${place.address ? `<br>${escapeHtml(place.address)}` : ""}` +
          (anchor?.minutes && people.length ? `<br>${t.byTransit}${describe(anchor.minutes)}` : ""),
      )
      .addTo(placeMarkers);
  }
}
renderPlaceMarkers();

// --- click anywhere (long press on touch): nearest grid sample --------------
// On touch a plain tap closes the listing card, and a drag could end as a tap.

map.on(TOUCH ? "contextmenu" : "click", (event: L.LeafletMouseEvent) => {
  if (!grid || !people.length) return;
  const row = Math.round((event.latlng.lat - grid.bounds.south) / latStep);
  const column = Math.round((event.latlng.lng - grid.bounds.west) / lngStep);
  const point = points.find((p: any) => p.row === row && p.column === column);
  if (!point?.minutes) return;
  L.popup()
    .setLatLng([point.lat, point.lng])
    .setContent(`${t.nearbyCommute}<br>${describe(point.minutes)}<br><span class="hint">${t.gridStep(t.meters(grid.stepMeters))}</span>`)
    .openOn(map);
});

// --- panel -----------------------------------------------------------------

function commuteWhen(): string {
  if (grid?.departureWindow) return t.departureWhen(escapeHtml(grid.departureWindow));
  const arrival = config.commute.arrival;
  const weekday = arrival?.weekday ? t.weekdays[arrival.weekday] ?? escapeHtml(arrival.weekday) : t.weekdays.Wednesday;
  return t.arrivalWhen(weekday, escapeHtml(arrival?.time ?? "09:00"));
}

function localeSwitchHtml() {
  return `<div class="locale-switch" role="group" aria-label="${t.languageLabel}">${(Object.keys(LOCALE_NAMES) as Locale[])
    .map(
      (id) =>
        `<button type="button" class="choice" data-locale="${id}" lang="${id}" aria-pressed="${id === locale}">${LOCALE_NAMES[id]}</button>`,
    )
    .join("")}</div>`;
}

function renderPanel() {
  const fetched = points.filter((p: any) => p.minutes).length;
  const panel = document.getElementById("panel")!;
  const hasBands = Boolean(grid) && MODES.length > 0;
  panel.innerHTML = `
    <div class="panel-head">
      <h1>${t.panelTitle}</h1>
      ${
        hasBands
          ? `<span class="mini-legend" aria-label="${t.legendAria}">${THRESHOLDS.map(
              (m) => `<span class="${enabledBands.has(m) ? "" : "off"}"><i style="background:${BAND_COLORS[m]}"></i>${m}</span>`,
            ).join("")}<span class="unit">${t.minutesUnit}</span></span>`
          : ""
      }
      <button type="button" class="panel-toggle" aria-controls="panel-body">
        <span class="when-open">${t.panelCollapse}</span><span class="when-collapsed">${t.panelExpand}</span>
      </button>
    </div>
    <div id="panel-body">
    ${
      sources.length > 1
        ? `<label class="source-label" for="source">${t.gridSourceLabel}</label>
    <select id="source">
      ${sources.map((s) => `<option value="${escapeHtml(s.id)}" ${s.id === activeSource?.id ? "selected" : ""}>${escapeHtml(s.label)}</option>`).join("")}
    </select>`
        : ""
    }
    ${
      hasBands && MODES.length > 1
        ? `<div class="mode">
      ${MODES.map(
        (mode) => `<label><input type="radio" name="mode" value="${escapeHtml(mode.id)}"
            ${mode.id === activeMode ? "checked" : ""}> ${mode.label}</label>`,
      ).join("")}
    </div>`
        : ""
    }
    ${
      hasBands
        ? `<div class="legend">
      ${THRESHOLDS.map(
        (m) => `<label class="legend-item"><input type="checkbox" name="band" value="${m}" ${enabledBands.has(m) ? "checked" : ""}>
          <span class="swatch" style="background:${BAND_COLORS[m]}"></span>${t.bandLegend(m)}</label>`,
      ).join("")}
    </div>`
        : ""
    }
    ${overlays.available ? `<h2>${t.mapLayers}</h2>${overlays.controlsHtml()}` : ""}
    <div class="note">
      ${
        hasBands
          ? `${t.commuteNote(commuteWhen(), t.tapVerb(TOUCH))}${fetched < points.length ? t.gridProgress(fetched, points.length) : ""}`
          : t.noCommuteGrid
      }
    </div>
    ${localeSwitchHtml()}
    </div>`;
  panel.querySelector(".panel-toggle")!.addEventListener("click", () => {
    const collapsed = panel.classList.toggle("collapsed");
    if (!collapsed) map.closePopup(); // on phones the sheet folds to its tab bar (src/listings.ts)
    try {
      localStorage.setItem(PANEL_COLLAPSED_KEY, collapsed ? "1" : "0");
    } catch {
      // not remembered
    }
  });
  panel
    .querySelector<HTMLSelectElement>("#source")
    ?.addEventListener("change", (event) => setSource((event.target as HTMLSelectElement).value));
  overlays.bind(panel);
  panel.querySelectorAll<HTMLInputElement>("input[name=band]").forEach((input) =>
    input.addEventListener("change", () => {
      const minutes = Number(input.value);
      if (input.checked) enabledBands.add(minutes);
      else enabledBands.delete(minutes);
      redrawBands();
    }),
  );
  panel.querySelectorAll<HTMLInputElement>("input[name=mode]").forEach((input) =>
    input.addEventListener("change", () => setMode(input.value)),
  );
  panel.querySelectorAll<HTMLButtonElement>("[data-locale]").forEach((button) =>
    button.addEventListener("click", () => setLocale(button.dataset.locale as Locale)),
  );
}

// Collapsed by default on phones, where the panel shares the screen with the list.
const PANEL_COLLAPSED_KEY = "rent-open.panelCollapsed";
{
  let saved: string | null = null;
  try {
    saved = localStorage.getItem(PANEL_COLLAPSED_KEY);
  } catch {
    // ignore
  }
  const collapsed = saved == null ? window.innerWidth <= 600 : saved === "1";
  document.getElementById("panel")!.classList.toggle("collapsed", collapsed);
}
renderPanel();
mountListings(map);

// Home button: back to the starting view (config.json map.center / zoom) after zooming in.
const HomeControl = L.Control.extend({
  onAdd() {
    const bar = L.DomUtil.create("div", "leaflet-bar home-control");
    const button = L.DomUtil.create("a", "", bar);
    button.href = "#";
    button.title = t.homeButton;
    button.setAttribute("role", "button");
    button.setAttribute("aria-label", t.homeButton);
    button.innerHTML = "⌂";
    L.DomEvent.disableClickPropagation(bar);
    L.DomEvent.on(button, "click", (event) => {
      L.DomEvent.preventDefault(event);
      map.closePopup();
      map.flyTo(...HOME_VIEW, { duration: 0.6 });
    });
    return bar;
  },
});
new HomeControl({ position: PHONE ? "topright" : "topleft" }).addTo(map);
