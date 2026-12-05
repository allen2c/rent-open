"""Estimate commute minutes for a coordinate from a cached commute grid."""

from __future__ import annotations

import math
from functools import cache

from .common import DATA, person_ids, read_json

# Preferred first: finer offline grid, then the Google 1 km grid.
GRID_FILES = [
    ("commute-grid-r5.json", "r5-static-gtfs-grid"),
    ("commute-grid.json", "google-grid-1km"),
]


@cache
def _grid():
    for name, method in GRID_FILES:
        grid = read_json(DATA / name)
        if grid:
            config = grid["config"]
            lookup = {(p["row"], p["column"]): p.get("minutes") or {} for p in grid["points"]}
            return config, lookup, method
    raise FileNotFoundError(f"no commute grid in {DATA}")


def estimate(lat: float, lng: float) -> dict:
    """Bilinear interpolation over the 4 surrounding grid points.

    Falls back to the nearest point with a value when a corner has no route.
    Returns {<person id>: min|None, ..., "method": ...} for every person in config.json.
    """
    config, lookup, method = _grid()
    bounds = config["bounds"]
    lat_step = config["stepMeters"] / 111320
    mid_lat = math.radians((bounds["south"] + bounds["north"]) / 2)
    lng_step = config["stepMeters"] / (111320 * math.cos(mid_lat))
    y = (lat - bounds["south"]) / lat_step
    x = (lng - bounds["west"]) / lng_step
    row0, column0 = math.floor(y), math.floor(x)
    fy, fx = y - row0, x - column0
    result: dict = {"method": method}
    for person in person_ids():
        corners = [
            ((row0, column0), (1 - fy) * (1 - fx)),
            ((row0, column0 + 1), (1 - fy) * fx),
            ((row0 + 1, column0), fy * (1 - fx)),
            ((row0 + 1, column0 + 1), fy * fx),
        ]
        values = [(lookup.get(cell, {}).get(person), weight) for cell, weight in corners]
        if all(v is not None for v, _ in values):
            result[person] = round(sum(v * w for v, w in values))
        else:
            nearest = max(values, key=lambda vw: (vw[0] is not None, vw[1]))
            result[person] = nearest[0]
    return result
