"""Build map overlay GeoJSON from public data (static GTFS + OpenStreetMap).

Outputs (<instance>/data/map-overlays/):
  rail-lines.geojson     metro / light rail / TRA / THSR lines, official colours
  rail-stations.geojson  stations of those lines (merged by name)
  bus-hubs.geojson       bus stops served by the most distinct routes
  landmarks.geojson      landmarks named in config.json map.overlays.landmarks, located via OSM

Area: config.json map.commuteGrid.bounds. Bus hubs count only city bus routes
whose route_id starts with one of map.overlays.busRoutePrefixes (TDX city codes,
e.g. TPE, NWT, TXG, KHH). Rail line names and colours below cover Taiwan's
metro and light-rail systems that the national GTFS feed labels; other routes
are skipped.

Usage (from routing/):
  uv run python build_map_overlays.py
"""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
import zipfile
from pathlib import Path

import polars as pl
from shapely.geometry import LineString, box, mapping, shape
from shapely.ops import unary_union

from instance import BOUNDS, CACHE, DATA, OVERLAYS, RAW, area_slug

GTFS_PATH = RAW / "gtfs-taiwan-national-tdx-mirror" / "tw-gtfs.zip"
OSM_PATH = CACHE / f"clip-{area_slug()}-taiwan-latest.osm.pbf"  # made by compute_commute_grid.py
OUT_DIR = DATA / "map-overlays"
MARGIN = 0.03
AREA = box(BOUNDS["west"] - MARGIN, BOUNDS["south"] - MARGIN, BOUNDS["east"] + MARGIN, BOUNDS["north"] + MARGIN)
SIMPLIFY_DEGREES = 0.00008  # ~8 m
# Bus hubs only matter where you search: the grid area unless map.overlays.busHubBounds says otherwise.
FOCUS = OVERLAYS.get("busHubBounds") or BOUNDS
# city bus route prefixes; excludes intercity buses and other cities
CITY_BUS_PREFIXES = tuple(OVERLAYS.get("busRoutePrefixes") or ())
BUS_HUB_COUNT = 25

# Official line colours (identity, not a data palette).
LINES = {
    ("TRTC", "BR"): ("文湖線", "#c48c31", "metro"),
    ("TRTC", "R"): ("淡水信義線", "#e3002c", "metro"),
    ("TRTC", "G"): ("松山新店線", "#008659", "metro"),
    ("TRTC", "O"): ("中和新蘆線", "#f8b61c", "metro"),
    ("TRTC", "BL"): ("板南線", "#0070bd", "metro"),
    ("NTMC", "Y"): ("環狀線", "#ffdb00", "metro"),
    ("NTMC", "K"): ("安坑輕軌", "#c3b091", "light-rail"),
    ("NTMC", "V"): ("淡海輕軌", "#e5554f", "light-rail"),
    ("NTMC", "LB"): ("三鶯線", "#77bcd6", "metro"),
    ("TYMC", "A"): ("機場捷運", "#8246af", "metro"),
    ("KRTC", "R"): ("高雄捷運紅線", "#e2211c", "metro"),
    ("KRTC", "O"): ("高雄捷運橘線", "#f8981d", "metro"),
    ("KRTC", "C"): ("高雄環狀輕軌", "#7cbd52", "light-rail"),
    ("TRA", "TRA"): ("台鐵", "#4d4d4d", "rail"),
    ("THSR", "THSR"): ("高鐵", "#ec6f1b", "high-speed-rail"),
}

# [(label, [OSM name variants])], e.g. {"label": "Taipei 101", "osmNames": ["台北101", "臺北101"]}
LANDMARKS = [(item["label"], item["osmNames"]) for item in OVERLAYS.get("landmarks") or []]


def read(archive: zipfile.ZipFile, name: str, columns: list[str]) -> pl.DataFrame:
    with archive.open(name) as handle:
        return pl.read_csv(handle.read(), columns=columns, infer_schema=False)


def line_key(agency: str, route_id: str) -> tuple[str, str] | None:
    if agency in ("TRA", "THSR"):
        return (agency, agency)
    parts = route_id.split("_")
    if len(parts) > 1 and (agency, parts[1]) in LINES:
        return (agency, parts[1])
    return None


def meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    dy = (a[0] - b[0]) * 111320
    dx = (a[1] - b[1]) * 111320 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)


def write(name: str, features: list[dict]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / name
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False) + "\n")
    print(f"wrote {path} ({len(features)} features, {path.stat().st_size / 1e3:.0f} kB)")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["rail", "bus-hubs", "landmarks"], help="rebuild one layer")
    only = parser.parse_args().only
    if only in (None, "rail"):
        build_gtfs_layers()  # ~5 min: reads all stop_times
    if only in (None, "bus-hubs"):
        build_bus_hubs()
    if only in (None, "landmarks"):
        build_landmarks()


def build_gtfs_layers() -> None:
    archive = zipfile.ZipFile(GTFS_PATH)
    routes = read(archive, "routes.txt", ["route_id", "agency_id", "route_short_name", "route_type"])
    trips = read(archive, "trips.txt", ["route_id", "trip_id", "shape_id"])
    stops = read(archive, "stops.txt", ["stop_id", "stop_name", "stop_lat", "stop_lon"]).with_columns(
        pl.col("stop_lat").cast(pl.Float64), pl.col("stop_lon").cast(pl.Float64)
    )
    inside = stops.filter(
        pl.col("stop_lat").is_between(BOUNDS["south"] - MARGIN, BOUNDS["north"] + MARGIN)
        & pl.col("stop_lon").is_between(BOUNDS["west"] - MARGIN, BOUNDS["east"] + MARGIN)
    )

    # --- rail lines: per line, the shapes clipped to the area, merged ------------
    rail_routes = {
        r["route_id"]: key
        for r in routes.iter_rows(named=True)
        if (key := line_key(r["agency_id"], r["route_id"])) is not None
    }
    rail_trips = trips.filter(pl.col("route_id").is_in(list(rail_routes)))
    shape_lines = rail_trips.select(["route_id", "shape_id"]).drop_nulls().unique()
    shape_ids = set(shape_lines["shape_id"])
    shapes = read(archive, "shapes.txt", ["shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"]).filter(
        pl.col("shape_id").is_in(shape_ids)
    )
    shapes = shapes.with_columns(
        pl.col("shape_pt_lat").cast(pl.Float64),
        pl.col("shape_pt_lon").cast(pl.Float64),
        pl.col("shape_pt_sequence").cast(pl.Int64),
    ).sort(["shape_id", "shape_pt_sequence"])
    geometry_by_shape = {
        shape_id: LineString(list(zip(group["shape_pt_lon"], group["shape_pt_lat"])))
        for (shape_id,), group in shapes.group_by("shape_id")
        if len(group) >= 2
    }
    by_line: dict[tuple[str, str], list] = {}
    for row in shape_lines.iter_rows(named=True):
        geometry = geometry_by_shape.get(row["shape_id"])
        if geometry is None:
            continue
        clipped = geometry.intersection(AREA)
        if not clipped.is_empty:
            by_line.setdefault(rail_routes[row["route_id"]], []).append(clipped)
    line_features = []
    for key, geometries in by_line.items():
        name, color, kind = LINES[key]
        # Shapes of the same line overlap (directions, short turns): buffer-free
        # union keeps one copy of identical segments; simplify drops jitter.
        merged = unary_union(geometries).simplify(SIMPLIFY_DEGREES, preserve_topology=False)
        line_features.append({
            "type": "Feature",
            "geometry": mapping(merged),
            "properties": {"name": name, "color": color, "kind": kind, "lineCode": key[1]},
        })
    write("rail-lines.geojson", line_features)

    # --- stations --------------------------------------------------------------
    stop_times = read(archive, "stop_times.txt", ["trip_id", "stop_id"])
    rail_stop_lines = (
        stop_times.join(rail_trips.select(["trip_id", "route_id"]), on="trip_id")
        .select(["stop_id", "route_id"])
        .unique()
        .join(inside, on="stop_id")
    )
    stations: dict[str, dict] = {}
    for row in rail_stop_lines.iter_rows(named=True):
        name, color, kind = LINES[rail_routes[row["route_id"]]]
        station_name = row["stop_name"].removesuffix("站") if kind != "rail" else row["stop_name"]
        point = (row["stop_lat"], row["stop_lon"])
        match = next(
            (s for s in stations.values() if s["name"] == station_name and meters(s["point"], point) < 400), None
        )
        if match is None:
            match = stations.setdefault(f"{station_name}-{len(stations)}", {"name": station_name, "point": point, "lines": {}})
        match["lines"][name] = color
    station_features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [s["point"][1], s["point"][0]]},
            "properties": {"name": s["name"], "lines": list(s["lines"]), "colors": list(s["lines"].values())},
        }
        for s in stations.values()
    ]
    write("rail-stations.geojson", station_features)


def build_bus_hubs() -> None:
    # --- bus hubs: stop names served by the most distinct routes ----------------
    if not CITY_BUS_PREFIXES:
        print("skipping bus hubs: config.json map.overlays.busRoutePrefixes is empty")
        return
    archive = zipfile.ZipFile(GTFS_PATH)
    routes = read(archive, "routes.txt", ["route_id", "route_short_name", "route_type"])
    trips = read(archive, "trips.txt", ["route_id", "trip_id"])
    stop_times = read(archive, "stop_times.txt", ["trip_id", "stop_id"])
    inside = read(archive, "stops.txt", ["stop_id", "stop_name", "stop_lat", "stop_lon"]).with_columns(
        pl.col("stop_lat").cast(pl.Float64), pl.col("stop_lon").cast(pl.Float64)
    ).filter(
        pl.col("stop_lat").is_between(FOCUS["south"], FOCUS["north"])
        & pl.col("stop_lon").is_between(FOCUS["west"], FOCUS["east"])
    )
    stations_geojson = json.loads((OUT_DIR / "rail-stations.geojson").read_text())
    station_points = [(f["geometry"]["coordinates"][1], f["geometry"]["coordinates"][0]) for f in stations_geojson["features"]]
    bus_routes = routes.filter(
        (pl.col("route_type") == "3")
        & pl.any_horizontal([pl.col("route_id").str.starts_with(prefix) for prefix in CITY_BUS_PREFIXES])
    ).select(["route_id", "route_short_name"])
    bus_stop_routes = (
        stop_times.join(trips.select(["trip_id", "route_id"]), on="trip_id")
        .join(bus_routes, on="route_id")
        .select(["stop_id", "route_short_name"])
        .unique()
        .join(inside, on="stop_id")
    )
    hubs: list[dict] = []
    for (stop_name,), group in bus_stop_routes.group_by("stop_name"):
        if "捷運" in stop_name:
            continue
        # One name can exist in several places; cluster by ~500 m.
        clusters: list[dict] = []
        for row in group.iter_rows(named=True):
            point = (row["stop_lat"], row["stop_lon"])
            cluster = next((c for c in clusters if meters(c["point"], point) < 500), None)
            if cluster is None:
                cluster = {"point": point, "routes": set()}
                clusters.append(cluster)
            cluster["routes"].add(row["route_short_name"])
        for cluster in clusters:
            hubs.append({"name": stop_name, "point": cluster["point"], "routeCount": len(cluster["routes"])})
    hubs = [h for h in hubs if all(meters(h["point"], p) > 300 for p in station_points)]
    hubs.sort(key=lambda h: -h["routeCount"])
    top: list[dict] = []
    for hub in hubs:
        if all(meters(hub["point"], t["point"]) > 600 for t in top):
            top.append(hub)
        if len(top) == BUS_HUB_COUNT:
            break
    write("bus-hubs.geojson", [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [h["point"][1], h["point"][0]]},
            "properties": {"name": h["name"], "routeCount": h["routeCount"]},
        }
        for h in top
    ])


def build_landmarks() -> None:
    if not LANDMARKS:
        print("skipping landmarks: config.json map.overlays.landmarks is empty")
        return
    names = sorted({n for _, variants in LANDMARKS for n in variants})
    with tempfile.TemporaryDirectory() as tmp:
        filtered = Path(tmp) / "landmarks.osm.pbf"
        exported = Path(tmp) / "landmarks.geojsonseq"
        subprocess.run(
            ["osmium", "tags-filter", str(OSM_PATH), "nwr/name=" + ",".join(names), "-o", str(filtered), "--overwrite"],
            check=True,
        )
        subprocess.run(["osmium", "export", str(filtered), "-f", "geojsonseq", "-o", str(exported), "--overwrite"],
                       check=True, capture_output=True)
        found: dict[str, list] = {}
        for line in exported.read_text().splitlines():
            line = line.strip("\x1e").strip()
            if not line:
                continue
            feature = json.loads(line)
            name = feature["properties"].get("name")
            geometry = shape(feature["geometry"])
            # prefer areas (buildings, parks) over a stray node with the same name
            found.setdefault(name, []).append((geometry.area, geometry.representative_point()))
    landmark_features = []
    for label, variants in LANDMARKS:
        candidates = [c for v in variants for c in found.get(v, [])]
        if not candidates:
            print(f"landmark not found in OSM: {label}")
            continue
        _, point = max(candidates, key=lambda c: c[0])
        landmark_features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [round(point.x, 6), round(point.y, 6)]},
            "properties": {"name": label},
        })
    write("landmarks.geojson", landmark_features)


if __name__ == "__main__":
    main()
