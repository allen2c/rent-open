"""Cut a national GTFS zip down to the study area (config.json map.commuteGrid.bounds) for R5.

Keeps stops inside the bounds (+ margin) and their parent stations, the
stop_times at those stops, trips with at least two remaining stops, and the
routes / agencies / services they use. Drops fares, shapes and translations,
which R5 does not need (the national feed's fare tables alone are ~7 GB).

Usage (from routing/):
  uv run python slim_gtfs.py ../data/raw/gtfs-taiwan-national-tdx-mirror/tw-gtfs.zip
Output: <instance>/data/raw/gtfs-slim/gtfs-slim-<bounds>.zip, where compute_commute_grid.py
finds it (skipped if it already exists; --force to rebuild)
"""

from __future__ import annotations

import argparse
import io
import zipfile
import polars as pl

from instance import BOUNDS, RAW, area_slug

MARGIN_DEGREES = 0.08  # keep stops a little outside the grid so edge trips route correctly
OUTPUT = RAW / "gtfs-slim" / f"gtfs-slim-{area_slug()}.zip"


def read(archive: zipfile.ZipFile, name: str) -> pl.DataFrame | None:
    if name not in archive.namelist():
        return None
    with archive.open(name) as handle:
        return pl.read_csv(handle.read(), infer_schema=False)  # all columns as strings


def read_required(archive: zipfile.ZipFile, name: str) -> pl.DataFrame:
    table = read(archive, name)
    if table is None:
        raise SystemExit(f"GTFS is missing {name}")
    return table


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if OUTPUT.exists() and not args.force:
        print(f"{OUTPUT} exists; use --force to rebuild")
        return

    archive = zipfile.ZipFile(args.source)
    stops = read_required(archive, "stops.txt")
    lat, lng = pl.col("stop_lat").cast(pl.Float64), pl.col("stop_lon").cast(pl.Float64)
    m = MARGIN_DEGREES
    inside = stops.filter(
        lat.is_between(BOUNDS["south"] - m, BOUNDS["north"] + m)
        & lng.is_between(BOUNDS["west"] - m, BOUNDS["east"] + m)
    )
    stop_ids = set(inside["stop_id"])
    if "parent_station" in stops.columns:
        stop_ids |= set(inside["parent_station"].drop_nulls())
    stops = stops.filter(pl.col("stop_id").is_in(stop_ids))
    print(f"stops {len(stops)}", flush=True)

    # The source feed has dangling references (e.g. ferry trips whose route is
    # missing), so keep only trips whose route, agency and service all exist.
    agency = read_required(archive, "agency.txt")
    routes = read_required(archive, "routes.txt")
    if "agency_id" in routes.columns and "agency_id" in agency.columns:
        routes = routes.filter(pl.col("agency_id").is_in(set(agency["agency_id"])))
    calendar = read(archive, "calendar.txt")
    calendar_dates = read(archive, "calendar_dates.txt")
    known_services = set(calendar["service_id"]) if calendar is not None else set()
    if calendar_dates is not None:
        known_services |= set(calendar_dates["service_id"])
    trips = read_required(archive, "trips.txt").filter(
        pl.col("route_id").is_in(set(routes["route_id"])) & pl.col("service_id").is_in(known_services)
    )

    stop_times = read_required(archive, "stop_times.txt").filter(
        pl.col("stop_id").is_in(stop_ids) & pl.col("trip_id").is_in(set(trips["trip_id"]))
    )
    trip_counts = stop_times.group_by("trip_id").len().filter(pl.col("len") >= 2)
    trip_ids = set(trip_counts["trip_id"])
    stop_times = stop_times.filter(pl.col("trip_id").is_in(trip_ids))
    print(f"stop_times {len(stop_times)}, trips {len(trip_ids)}", flush=True)

    trips = trips.filter(pl.col("trip_id").is_in(trip_ids))
    if "shape_id" in trips.columns:
        trips = trips.drop("shape_id")
    if "direction_id" in trips.columns:
        # GTFS allows only 0 and 1; some city feeds use 2 for loop routes, which R5 rejects
        trips = trips.with_columns(
            pl.when(pl.col("direction_id").is_in(["0", "1"])).then(pl.col("direction_id")).otherwise(None).alias("direction_id")
        )
    routes = routes.filter(pl.col("route_id").is_in(set(trips["route_id"])))
    if "agency_id" in routes.columns and "agency_id" in agency.columns:
        agency = agency.filter(pl.col("agency_id").is_in(set(routes["agency_id"])))
    service_ids = set(trips["service_id"])

    tables = {
        "agency.txt": agency,
        "stops.txt": stops,
        "routes.txt": routes,
        "trips.txt": trips,
        "stop_times.txt": stop_times,
    }
    for name in ("calendar.txt", "calendar_dates.txt"):
        table = read(archive, name)
        if table is not None:
            tables[name] = table.filter(pl.col("service_id").is_in(service_ids))
    frequencies = read(archive, "frequencies.txt")
    if frequencies is not None:
        tables["frequencies.txt"] = frequencies.filter(pl.col("trip_id").is_in(trip_ids))
    transfers = read(archive, "transfers.txt")
    if transfers is not None:
        tables["transfers.txt"] = transfers.filter(
            pl.col("from_stop_id").is_in(stop_ids) & pl.col("to_stop_id").is_in(stop_ids)
        )
    tables = {name: table for name, table in tables.items() if len(table)}  # R5 rejects empty optional tables
    feed_info = read(archive, "feed_info.txt")
    if feed_info is not None:
        tables["feed_info.txt"] = feed_info

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(OUTPUT, "w", zipfile.ZIP_DEFLATED) as out:
        for name, table in tables.items():
            buffer = io.BytesIO()
            table.write_csv(buffer)
            out.writestr(name, buffer.getvalue())
    print(f"wrote {OUTPUT} ({OUTPUT.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
