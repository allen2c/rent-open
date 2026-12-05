import L from "leaflet";
import { t } from "./i18n";

// Reference layers that help judge relative position, from <instance>/data/map-overlays/
// (rail-lines, rail-stations, bus-hubs, landmarks .geojson; each optional). All on by default.
const overlayFiles = import.meta.glob("@instance-data/map-overlays/*.geojson", { eager: true, query: "?raw", import: "default" });
function features(name: string): any[] {
  const entry = Object.entries(overlayFiles).find(([path]) => path.split("/").pop() === `${name}.geojson`);
  if (!entry) return [];
  try {
    return JSON.parse(entry[1] as string).features ?? [];
  } catch {
    console.warn(`map overlay ${name}.geojson is not valid GeoJSON`);
    return [];
  }
}

type LayerId = "rail" | "bus" | "landmarks";
const LAYER_LABELS: Record<LayerId, string> = {
  rail: t.layerRail,
  bus: t.layerBus,
  landmarks: t.layerLandmarks,
};
const STATION_LABEL_ZOOM = 14;
const BUS_LABEL_ZOOM = 15;
const LANDMARK_LABEL_ZOOM = 12;

const escapeHtml = (s: unknown) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

export function mountOverlays(map: L.Map) {
  // Above commute bands (350), below listing markers (overlayPane 400).
  // Reference layers stay quiet so listing markers keep the attention:
  // the whole rail/station pane is faded, and lines and stops are thin.
  for (const [pane, z, opacity] of [["rail", 370, 0.5], ["stations", 380, 0.6], ["references", 390, 0.8]] as const) {
    const element = map.createPane(pane);
    element.style.zIndex = String(z);
    element.style.opacity = String(opacity);
  }
  const railRenderer = L.svg({ pane: "rail" });

  // --- rail lines + stations -------------------------------------------------
  const rail = L.layerGroup();
  const lineStyle = (kind: string, color: string): L.PathOptions[] => {
    if (kind === "rail") {
      // classic railway look: dark line with white dashes
      return [
        { color, weight: 3, opacity: 1 },
        { color: "#ffffff", weight: 1.5, opacity: 1, dashArray: "5 7" },
      ];
    }
    const width = kind === "light-rail" ? 2 : kind === "high-speed-rail" ? 2.5 : 3;
    return [
      { color: "#ffffff", weight: width + 2, opacity: 0.8 },
      { color, weight: width, opacity: 1, dashArray: kind === "high-speed-rail" ? "10 5" : undefined },
    ];
  };
  // draw conventional and high-speed rail first so metro lines sit on top
  const order = ["rail", "high-speed-rail", "light-rail", "metro"];
  const lineFeatures = features("rail-lines").sort(
    (a: any, b: any) => order.indexOf(a.properties.kind) - order.indexOf(b.properties.kind),
  );
  for (const feature of lineFeatures) {
    const { kind, color, name } = feature.properties;
    for (const style of lineStyle(kind, color)) {
      L.geoJSON(feature, { style: { ...style, renderer: railRenderer, interactive: false } as L.PathOptions }).addTo(rail);
    }
    L.geoJSON(feature, {
      style: { opacity: 0, weight: 12, renderer: railRenderer } as L.PathOptions,
    })
      .bindTooltip(escapeHtml(name), { sticky: true })
      .addTo(rail);
  }
  const stationMarkers: L.CircleMarker[] = [];
  for (const feature of features("rail-stations")) {
    const [lng, lat] = feature.geometry.coordinates;
    const { name, lines = [], colors = [] } = feature.properties;
    const transfer = lines.length > 1;
    const marker = L.circleMarker([lat, lng], {
      pane: "stations",
      radius: transfer ? 3.5 : 2.5,
      color: transfer ? "#55554f" : colors[0] ?? "#55554f",
      weight: 1.5,
      fillColor: "#ffffff",
      fillOpacity: 1,
    }).bindTooltip(`${escapeHtml(name)}<span class="station-lines">${t.join(lines.map(escapeHtml))}</span>`, {
      direction: "right",
      offset: [6, 0],
      className: "station-label",
    });
    marker.addTo(rail);
    stationMarkers.push(marker);
  }

  // --- bus hubs ------------------------------------------------------------------
  const bus = L.layerGroup();
  const busIcon = L.divIcon({ className: "bus-hub-icon", html: `<span>${t.busGlyph}</span>`, iconSize: [16, 16] });
  const busMarkers: L.Marker[] = [];
  for (const feature of features("bus-hubs")) {
    const [lng, lat] = feature.geometry.coordinates;
    const { name, routeCount } = feature.properties;
    const marker = L.marker([lat, lng], { icon: busIcon, pane: "references", keyboard: false })
      .bindTooltip(`${escapeHtml(name)}<span class="station-lines">${routeCount != null ? t.busRoutes(routeCount) : ""}</span>`, {
        direction: "right",
        offset: [8, 0],
        className: "bus-label",
      })
      .addTo(bus);
    busMarkers.push(marker);
  }

  // --- landmarks -----------------------------------------------------------------
  const landmarkLayer = L.layerGroup();
  const landmarkMarkers: L.Marker[] = [];
  for (const feature of features("landmarks")) {
    const [lng, lat] = feature.geometry.coordinates;
    const marker = L.marker([lat, lng], {
      icon: L.divIcon({ className: "landmark-icon", html: "<span>◆</span>", iconSize: [14, 14] }),
      pane: "references",
      keyboard: false,
    })
      .bindTooltip(escapeHtml(feature.properties.name), { direction: "top", offset: [0, -6], className: "landmark-label" })
      .addTo(landmarkLayer);
    landmarkMarkers.push(marker);
  }

  // Labels stay on permanently once zoomed in far enough; hover-only before that.
  function syncLabels() {
    const zoom = map.getZoom();
    const setPermanent = (marker: L.Layer & { getTooltip(): L.Tooltip | undefined }, on: boolean) => {
      const tooltip = marker.getTooltip();
      if (!tooltip || tooltip.options.permanent === on) return;
      tooltip.options.permanent = on;
      (marker as any).closeTooltip();
      if (on) (marker as any).openTooltip();
    };
    stationMarkers.forEach((m) => setPermanent(m, zoom >= STATION_LABEL_ZOOM));
    busMarkers.forEach((m) => setPermanent(m, zoom >= BUS_LABEL_ZOOM));
    landmarkMarkers.forEach((m) => setPermanent(m, zoom >= LANDMARK_LABEL_ZOOM));
  }
  map.on("zoomend", syncLabels);

  const layers: Record<LayerId, L.LayerGroup> = { rail, bus, landmarks: landmarkLayer };
  // a layer without any data has no switch
  const available = (Object.keys(layers) as LayerId[]).filter((id) => layers[id].getLayers().length);
  const enabled = new Set<LayerId>(available);
  enabled.forEach((id) => layers[id].addTo(map));
  syncLabels();

  return {
    available: available.length > 0,
    controlsHtml: () => `
      <div class="layer-toggles">${available
        .map(
          (id) => `<label><input type="checkbox" name="overlay" value="${id}" ${enabled.has(id) ? "checked" : ""}> ${LAYER_LABELS[id]}</label>`,
        )
        .join("")}</div>`,
    bind(container: ParentNode) {
      container.querySelectorAll<HTMLInputElement>("input[name=overlay]").forEach((input) =>
        input.addEventListener("change", () => {
          const id = input.value as LayerId;
          if (input.checked) {
            enabled.add(id);
            layers[id].addTo(map);
            syncLabels();
          } else {
            enabled.delete(id);
            map.removeLayer(layers[id]);
          }
        }),
      );
    },
  };
}
