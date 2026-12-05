"""Free address geocoding with OSM Nominatim, for listings whose source gives no coordinates.

Nominatim's usage policy: at most 1 request per second, an identifying
User-Agent, and cache results. Every query (hit or miss) is cached in
data/cache/geocode-nominatim.json, so each address is asked once ever.
Addresses are retried with less detail (號 → 弄 → 巷 → road) until one matches.
"""

from __future__ import annotations

import re
import threading
import time

import httpx

from .common import DATA, city, normalize_city, read_json, write_json

CACHE_PATH = DATA / "cache" / "geocode-nominatim.json"
URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "rent-open-collector/0.1 (+https://github.com/allen2c/rent-open)"
_lock = threading.Lock()
_last_request = 0.0


def _query(address: str) -> dict | None:
    global _last_request
    cache = read_json(CACHE_PATH, {})
    if address in cache:
        return cache[address]
    wait = 1.1 - (time.time() - _last_request)
    if wait > 0:
        time.sleep(wait)
    _last_request = time.time()
    response = httpx.get(
        URL,
        params={"q": address, "format": "jsonv2", "limit": 1, "countrycodes": "tw"},
        headers={"User-Agent": USER_AGENT},
        timeout=20,
    )
    response.raise_for_status()
    rows = response.json()
    result = {"lat": float(rows[0]["lat"]), "lng": float(rows[0]["lon"]), "kind": rows[0]["addresstype"]} if rows else None
    cache[address] = result
    write_json(CACHE_PATH, cache)
    return result


def coarser_addresses(address: str) -> list[str]:
    """臺北市內湖區成功路四段61巷22弄3號 → itself, …22弄, …61巷, …成功路四段."""
    address = normalize_city(address.strip())
    full = address if re.match(r"^\S{2}[市縣]", address) else f"{city()}{address}"
    candidates = [full]
    for pattern in (r"\d+(?:之\d+)?號.*$", r"\d+弄$", r"\d+巷$"):
        trimmed = re.sub(pattern, "", candidates[-1])
        if trimmed != candidates[-1]:
            candidates.append(trimmed)
    return candidates


def locate(address: str) -> dict | None:
    """Returns {"lat", "lng", "matched", "precision"} or None. Thread-safe, rate limited."""
    if not address:
        return None
    with _lock:
        for candidate in coarser_addresses(address):
            hit = _query(candidate)
            if hit:
                precision = "exact" if candidate.endswith("號") else "street"
                return {"lat": hit["lat"], "lng": hit["lng"], "matched": candidate, "precision": precision}
    return None
