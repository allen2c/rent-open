"""Offline transit commute grid with r5py (static GTFS + OpenStreetMap).

Free replacement for the Google Routes grid. Output has the same shape as
data/commute-grid.json so the frontend can switch between them (the r5 grid
wins when both exist).

Travel time = median over departures every minute in a one-hour window
(default 08:00-09:00 local time on --date), home -> each person's destination
(config.json people[].destination), walk + transit. Bounds: config.json
map.commuteGrid.bounds.

Resumable: origins are processed in chunks; each finished chunk is cached in
<instance>/data/cache/commute-grid-r5-chunks-*/ and skipped on re-run.

Usage (from routing/):
  uv run python compute_commute_grid.py --date 2026-11-11
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import math
import os
import subprocess
import time
from pathlib import Path

from instance import BOUNDS, CACHE, DATA, INSTANCE_DIR, RAW, TIMEZONE, anchors, area_slug, destinations

OUTPUT_PATH = DATA / "commute-grid-r5.json"
CLIP_MARGIN_DEGREES = 0.05
# Homebrew's openjdk@21 on macOS; set JAVA_HOME yourself elsewhere
DEFAULT_JAVA_HOME = "/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True, help="weekday inside GTFS service range, YYYY-MM-DD")
    parser.add_argument("--departure", default="08:00", help="window start, local time")
    parser.add_argument("--window-minutes", type=int, default=60)
    parser.add_argument("--step-meters", type=int, default=250)
    parser.add_argument("--max-minutes", type=int, default=120)
    parser.add_argument("--chunk-size", type=int, default=1500)
    parser.add_argument("--osm", help="OSM .pbf (default: first data/raw/openstreetmap-*/*.pbf)")
    parser.add_argument("--gtfs", nargs="*",
                        help="GTFS zips (default: the slim_gtfs.py output for these bounds, else data/raw/gtfs-*/*.zip)")
    return parser.parse_args()


def clipped_osm(source: Path) -> Path:
    """Clip a large OSM extract to the study area once; cached."""
    target = CACHE / f"clip-{area_slug()}-{source.stem.removesuffix('.osm')}.osm.pbf"
    if target.exists():
        return target
    CACHE.mkdir(parents=True, exist_ok=True)
    m = CLIP_MARGIN_DEGREES
    bbox = f"{BOUNDS['west'] - m},{BOUNDS['south'] - m},{BOUNDS['east'] + m},{BOUNDS['north'] + m}"
    subprocess.run(["osmium", "extract", "--bbox", bbox, "--overwrite", "-o", str(target), str(source)], check=True)
    return target


def grid_points(step_meters: int) -> list[dict]:
    lat_step = step_meters / 111320
    mid_lat = math.radians((BOUNDS["south"] + BOUNDS["north"]) / 2)
    lng_step = step_meters / (111320 * math.cos(mid_lat))
    points = []
    row = 0
    while BOUNDS["south"] + row * lat_step <= BOUNDS["north"]:
        column = 0
        while BOUNDS["west"] + column * lng_step <= BOUNDS["east"]:
            points.append({
                "id": f"row-{row}-column-{column}",
                "row": row,
                "column": column,
                "lat": round(BOUNDS["south"] + row * lat_step, 6),
                "lng": round(BOUNDS["west"] + column * lng_step, 6),
            })
            column += 1
        row += 1
    return points


def main() -> None:
    args = parse_args()
    if Path(DEFAULT_JAVA_HOME).exists():
        os.environ.setdefault("JAVA_HOME", DEFAULT_JAVA_HOME)

    # Imported late so --help works without starting the JVM.
    import geopandas as gpd
    import r5py
    from shapely.geometry import Point

    osm_files = sorted(glob.glob(str(RAW / "openstreetmap-*" / "*.pbf")))
    if not args.osm and not osm_files:
        raise SystemExit("no OSM extract found under data/raw/openstreetmap-*/ (see docs/commute.md)")
    osm_source = Path(args.osm) if args.osm else Path(osm_files[0])
    slim = RAW / "gtfs-slim" / f"gtfs-slim-{area_slug()}.zip"
    default_gtfs = [str(slim)] if slim.exists() else sorted(
        p for p in glob.glob(str(RAW / "gtfs-*" / "*.zip")) if "/gtfs-slim/" not in p)
    gtfs_paths = [Path(p) for p in (args.gtfs or default_gtfs)]
    if not gtfs_paths:
        raise SystemExit("no GTFS zips found under data/raw/gtfs-*/")
    print(f"OSM {osm_source.name}; GTFS {[p.name for p in gtfs_paths]}", flush=True)

    people = destinations()

    network = r5py.TransportNetwork(clipped_osm(osm_source), [str(p) for p in gtfs_paths])

    def frame(rows: list[dict]) -> gpd.GeoDataFrame:
        return gpd.GeoDataFrame(
            {"id": [r["id"] for r in rows]},
            geometry=[Point(r["lng"], r["lat"]) for r in rows],
            crs="EPSG:4326",
        )

    targets = frame(people)
    departure = dt.datetime.fromisoformat(f"{args.date}T{args.departure}")

    def travel_minutes(origins: list[dict]) -> dict[str, dict[str, int | None]]:
        matrix = r5py.TravelTimeMatrix(
            network,
            origins=frame(origins),
            destinations=targets,
            departure=departure,
            departure_time_window=dt.timedelta(minutes=args.window_minutes),
            transport_modes=[r5py.TransportMode.TRANSIT, r5py.TransportMode.WALK],
            max_time=dt.timedelta(minutes=args.max_minutes),
            percentiles=[50],
        )
        result: dict[str, dict[str, int | None]] = {}
        for row in matrix.itertuples(index=False):
            value = row.travel_time
            result.setdefault(row.from_id, {})[row.to_id] = None if value != value else int(value)
        return result

    places = anchors()
    if places:
        place_minutes = travel_minutes(places)
        for place in places:
            place["minutes"] = place_minutes.get(place["id"], {})
            print(f"{place['id']}: {place['minutes']}", flush=True)

    points = grid_points(args.step_meters)
    people_tag = "-".join(p["id"] for p in people)
    chunk_dir = CACHE / (f"commute-grid-r5-chunks-{area_slug()}-{people_tag}-{args.date}-"
                         f"{args.departure.replace(':', '')}-{args.step_meters}m")
    chunk_dir.mkdir(parents=True, exist_ok=True)
    chunks = [points[i:i + args.chunk_size] for i in range(0, len(points), args.chunk_size)]
    started = time.time()
    computed = 0
    for index, chunk in enumerate(chunks):
        chunk_path = chunk_dir / f"chunk-{index:04d}.json"
        if not chunk_path.exists():
            chunk_path.write_text(json.dumps(travel_minutes(chunk)))
            computed += 1
        minutes = json.loads(chunk_path.read_text())
        for point in chunk:
            point["minutes"] = minutes.get(point["id"], {p["id"]: None for p in people})
        remaining = len(chunks) - index - 1
        eta = (time.time() - started) / computed * remaining if computed else 0
        print(f"chunk {index + 1}/{len(chunks)}, ETA {eta / 60:.1f} min", flush=True)

    rows = max(p["row"] for p in points) + 1
    columns = max(p["column"] for p in points) + 1
    OUTPUT_PATH.write_text(json.dumps({
        "config": {
            "source": "r5py static GTFS + OpenStreetMap",
            "bounds": BOUNDS,
            "stepMeters": args.step_meters,
            "rows": rows,
            "columns": columns,
            "departureWindow": f"{args.date} {args.departure} +{args.window_minutes}min {TIMEZONE}, median",
            "gtfsFeeds": [p.name for p in gtfs_paths],
            "osmExtract": osm_source.name,
            "people": [p["id"] for p in people],
        },
        "anchors": places,
        "points": points,
    }) + "\n")
    print(f"wrote {OUTPUT_PATH.relative_to(INSTANCE_DIR)} ({len(points)} points)")


if __name__ == "__main__":
    main()
