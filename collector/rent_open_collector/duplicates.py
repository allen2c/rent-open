"""Same-flat matching across posts, mirroring flatMatch() in src/listing-data.ts.

The frontend does the grouping users see; this copy only lets the daily report
say which new posts match a flat already posted on another source. Keep the
thresholds in step with src/listing-data.ts.
"""

from __future__ import annotations

import math

DUPLICATE_METERS = 300


def _close(a, b, tolerance: float) -> bool:
    return a is not None and b is not None and abs(a - b) <= tolerance


def _prices_close(a, b) -> bool:
    return _close(a, b, max(200, max(a or 0, b or 0) * 0.01))


def _meters(a: dict, b: dict) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (a["lat"], a["lng"], b["lat"], b["lng"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6_371_008 * math.asin(math.sqrt(h))


AREA_KEYS = ("indoorPing", "buildingPingExcludingCommon", "rentedPing")


def _areas(listing: dict) -> list[float]:
    breakdown = listing.get("areaBreakdown") or {}
    values = [listing.get("areaPing"), *(breakdown.get(k) for k in AREA_KEYS)]
    return [v for v in values if isinstance(v, (int, float)) and v > 0]


def _area_gap(a: dict, b: dict) -> tuple[float, float] | None:
    """(smallest difference, larger of that pair) over every area each post states."""
    pairs = [(abs(x - y), max(x, y)) for x in _areas(a) for y in _areas(b)]
    return min(pairs) if pairs else None


def flat_match(a: dict, b: dict) -> str | None:
    """'same', 'possible' (one of height/rooms/area/distance differs) or None."""
    if not a.get("location") or not b.get("location") or a.get("floor") != b.get("floor"):
        return None
    if not _prices_close(a.get("totalMonthlyTwd"), b.get("totalMonthlyTwd")) and not _prices_close(a.get("rentTwd"), b.get("rentTwd")):
        return None
    meters = _meters(a["location"], b["location"])
    area = _area_gap(a, b)
    if meters > 1000 or area is None or area[0] > area[1] * 0.08:
        return None
    differences = sum([
        a.get("totalFloors") != b.get("totalFloors"),
        a.get("rooms") != b.get("rooms"),
        area[0] > 0.1,
        meters > DUPLICATE_METERS,
    ])
    return "same" if differences == 0 else "possible" if differences == 1 else None


def cross_source_matches(new: list[dict], everything: list[dict]) -> list[tuple[dict, dict, str]]:
    """(new post, post on another source, kind) for every new active post that matches."""
    by_floor: dict = {}
    for listing in everything:
        if listing.get("listingStatus") == "active":
            by_floor.setdefault(listing.get("floor"), []).append(listing)
    matches = []
    for listing in new:
        for other in by_floor.get(listing.get("floor"), []):
            if other["source"] != listing["source"] and (kind := flat_match(listing, other)):
                matches.append((listing, other, kind))
    return matches
