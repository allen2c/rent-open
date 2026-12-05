"""Shared steps after a source has fetched its raw pages: build and photos.

A source's `normalize(raw)` returns a *draft*: the listing fields the site
states (null when it does not), plus two working keys that `finish` removes:

  jevInputs  {"layout": str, "floor": str}  extra text for Jev
  photoUrls  [str]                          photo URLs in display order

`finish` then does everything that is the same for every source: Jev text
and photo decisions, shared-unit and exclusion flags, text rules, address geocoding,
commute estimate, criteria, and keeping our own fields from the previous build.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import os
import threading
import time
from types import ModuleType

import httpx

from . import commute, criteria, geocode, jev_photos, jev_text, listing_rules
from .common import PHOTOS_DIR, INSTANCE_DIR, list_snapshot, load_env, log, out_dir, raw_dir, read_json, write_json


JEV_RETRY_WAIT_SECONDS = (30, 60, 120, 240)  # on top of the client's own short retries


class RetryingJevCalls:
    """Wraps `client.system_one` so overload, rate limit, 5xx and connection errors
    wait and retry instead of failing the whole source build."""

    def __init__(self, inner, wait_seconds=JEV_RETRY_WAIT_SECONDS, sleep=time.sleep):
        self.inner, self.wait_seconds, self.sleep = inner, wait_seconds, sleep

    def create(self, **kwargs):
        from jev_lite import APIConnectionError, InternalServerError, RateLimitError
        for wait in (*self.wait_seconds, None):
            try:
                return self.inner.create(**kwargs)
            except (InternalServerError, RateLimitError, APIConnectionError) as error:
                if wait is None:
                    raise
                log(f"Jev {type(error).__name__}, retrying in {wait} s")
                self.sleep(wait)


class RetryingJevClient:
    def __init__(self, inner, **retry_options):
        self.system_one = RetryingJevCalls(inner.system_one, **retry_options)


def jev_available() -> bool:
    """Jev needs TYPESAFE_API_KEY (instance .env); without it the collector uses text rules only."""
    load_env()
    return bool(os.environ.get("TYPESAFE_API_KEY"))


def jev_enabled(requested: bool) -> bool:
    if requested and not jev_available():
        log("TYPESAFE_API_KEY not set: skipping Jev (text rules only; photo questions stay unanswered)")
        return False
    return requested


def jev_client():
    load_env()
    from jev_lite import TypeSafe
    return RetryingJevClient(TypeSafe(model=jev_text.MODEL))


def run_jev(listing: dict, inputs: dict, previous: dict, client) -> dict | None:
    """Reuse the previous answers unless the text Jev reads has changed."""
    title, tags, description = listing.get("title") or "", listing.get("sourceTags") or [], listing.get("description") or ""
    input_hash = hashlib.sha256(
        "|".join([title, inputs.get("layout") or "", inputs.get("floor") or "", "、".join(tags), description]).encode()
    ).hexdigest()[:16]
    jev = previous.get("jev")
    args = (title, inputs.get("layout") or "", tags, inputs.get("floor") or "", description)
    if client and (not jev or jev.get("inputHash") != input_hash):
        jev = jev_text.classify(client, *args)
        jev["inputHash"] = input_hash
    elif client and (missing := [q for q in jev_text.QUESTIONS if q not in jev.get("answers", {})]):
        # a question added later: ask only that one, keep the earlier answers as they were
        extra = jev_text.classify(client, *args, only=missing)
        jev = {**jev, "answers": {**jev["answers"], **extra["answers"]},
               "probabilities": {**jev["probabilities"], **extra["probabilities"]},
               "followUpRequestIds": [*jev.get("followUpRequestIds", []), extra["requestId"]]}
    return jev


def finish(draft: dict, raw: dict, previous: dict | None, client) -> dict:
    listing = dict(draft)
    previous = previous or {}
    inputs = listing.pop("jevInputs", {})
    photo_urls = listing.pop("photoUrls", [])
    listing["firstSeenAt"] = previous.get("firstSeenAt") or raw["fetchedAt"]
    listing["lastSeenAt"] = raw["fetchedAt"]

    if not listing.get("location") and listing.get("address"):
        located = geocode.locate(listing["address"])
        if located:
            listing["location"] = {"lat": located["lat"], "lng": located["lng"]}
            listing["locationPrecision"] = located["precision"]
            listing["locationSource"] = "nominatim-address"

    jev = run_jev(listing, inputs, previous, client)
    answers = (jev or {}).get("answers", {})
    listing["jev"] = jev
    listing["unitKind"] = listing_rules.resolve_unit_kind(
        listing.get("unitKind"), jev, listing.get("title") or "", listing.get("description") or "")
    if listing.get("hasBalcony") is None:
        listing["hasBalcony"] = jev_text.to_tri_state(answers.get("has_balcony"))
    kitchen = jev_text.to_tri_state(answers.get("has_kitchen"))
    if kitchen is None:
        kitchen = listing.get("hasKitchen")
    if kitchen is None and listing.get("cookingAllowed"):
        kitchen = True
    listing["hasKitchen"] = kitchen
    if listing.get("taxDeductible") is None:
        listing["taxDeductible"] = jev_text.to_tri_state(answers.get("tax_filing"))

    flag = listing_rules.exclusion_flag
    regular = listing.get("buildingType") in listing_rules.REGULAR_BUILDINGS
    listing["isRooftopAddition"] = flag(listing.get("isRooftopAddition"), answers.get("rooftop_addition"), False)
    listing["isBasement"] = flag(listing.get("isBasement"), answers.get("basement"), False)
    # a source that sets these keys to None is saying "needs review" (e.g. an added room);
    # the regular-building / whole-unit defaults only apply when the source says nothing
    listing["isSheetMetalStructure"] = flag(listing.get("isSheetMetalStructure"), answers.get("sheet_metal_structure"),
                                            regular and "isSheetMetalStructure" not in draft)
    listing["isIllegalPartition"] = flag(listing.get("isIllegalPartition"), answers.get("illegal_partition"),
                                         listing["unitKind"] == "whole-unit" and "isIllegalPartition" not in draft)
    listing_rules.apply_text_rules(listing)
    listing["isDuplex"] = listing_rules.resolve_duplex(listing, jev)

    kept = {p["sourceUrl"]: p for p in previous.get("photos", [])}
    listing["photos"] = [kept.get(url, {"sourceUrl": url, "localPath": None, "capturedBy": None}) for url in photo_urls]
    # needs downloaded photos: a new listing gets its answer on the build after `photos`
    listing["jevPhotos"] = jev_photos.run(listing, previous, client)
    listing["bedPlacement"] = jev_photos.bed_placement(listing["jevPhotos"])
    listing["jevWindowAc"] = jev_photos.run_window_ac(listing, previous, client)
    listing["hasWindowAc"] = jev_photos.has_window_ac(listing["jevWindowAc"])
    location = listing.get("location")
    if location:
        listing["commute"] = commute.estimate(location["lat"], location["lng"])
        if listing.get("locationPrecision") not in ("exact", "street") or listing.get("locationSource") == "nominatim-address":
            listing["commute"]["approximate"] = True
    else:
        listing["commute"] = None
    listing["criteria"] = criteria.evaluate(listing)
    listing["review"] = previous.get("review") or {"status": "new", "notes": "", "rating": None}
    return listing


def raw_paths(source: ModuleType) -> list:
    return sorted(p for p in raw_dir(source.SOURCE).glob("*.json") if p.name != list_snapshot(source.SOURCE).name)


def build(source: ModuleType, use_jev: bool, workers: int) -> list[dict]:
    """Normalize every raw page of `source` into data/listings/<source>/ (removed when no longer listed)."""
    seen_ids = set((read_json(list_snapshot(source.SOURCE)) or {"items": {}})["items"])
    raws = raw_paths(source)
    client = jev_client() if jev_enabled(use_jev) else None
    target_dir = out_dir(source.SOURCE)

    def one(raw_path):
        raw = read_json(raw_path)
        out_path = target_dir / f"{raw_path.stem}.json"
        listing = finish(source.normalize(raw), raw, read_json(out_path), client)
        if raw_path.stem not in seen_ids:
            listing["listingStatus"] = "removed"
        write_json(out_path, listing)
        return listing

    started, results = time.time(), []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for done, listing in enumerate(pool.map(one, raws), 1):
            results.append(listing)
            if done % 50 == 0:
                log(f"{source.SOURCE}: built {done}/{len(raws)}, ETA {(time.time() - started) / done * (len(raws) - done) / 60:.1f} min")
    passing = sum(1 for l in results if l["criteria"]["passes"] and l["listingStatus"] == "active")
    unknown_only = sum(1 for l in results if not l["criteria"]["failed"] and l["criteria"]["unknown"])
    log(f"{source.SOURCE}: built {len(results)} listings: {passing} pass all, {unknown_only} pass except unknowns")
    return results


# at most one request per second to each photo host, however many workers there are
PHOTO_MIN_INTERVAL_SECONDS = 1.0


class HostPacer:
    """Spaces requests to the same host at least `interval` seconds apart, across threads."""

    def __init__(self, interval: float):
        self.interval = interval
        self.next_slot: dict[str, float] = {}
        self.lock = threading.Lock()

    def wait(self, url: str) -> None:
        host = httpx.URL(url).host
        with self.lock:
            now = time.monotonic()
            slot = max(now, self.next_slot.get(host, 0.0))
            self.next_slot[host] = slot + self.interval
        if slot > now:
            time.sleep(slot - now)


def download_photos(source: ModuleType, max_listings: int, workers: int) -> int:
    """Download photos for up to max_listings listings; returns listings still missing photos."""
    files = sorted(out_dir(source.SOURCE).glob("*.json"))
    todo = [f for f in files if any(p.get("localPath") is None for p in (read_json(f).get("photos") or []))]
    log(f"{source.SOURCE}: listings with missing photos {len(todo)}, this run {min(len(todo), max_listings)}")
    http = httpx.Client(headers={"User-Agent": "Mozilla/5.0", **getattr(source, "PHOTO_HEADERS", {})}, timeout=30,
                        follow_redirects=True)
    pacer = HostPacer(PHOTO_MIN_INTERVAL_SECONDS)

    def fetch(job):
        url, target = job
        if target.exists():
            return True
        pacer.wait(url)
        try:
            response = http.get(url)
        except httpx.TransportError:
            return False
        if response.status_code != 200 or not response.headers.get("content-type", "").startswith("image/"):
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(response.content)
        return True

    started = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for done, path in enumerate(todo[:max_listings], 1):
            listing = read_json(path)
            jobs = [(p["sourceUrl"], PHOTOS_DIR / listing["id"] / f"{i:02d}.jpg") for i, p in enumerate(listing["photos"])]
            for photo, ok, (_, target) in zip(listing["photos"], pool.map(fetch, jobs), jobs):
                if ok:
                    photo["localPath"] = str(target.relative_to(INSTANCE_DIR))
                    photo["capturedBy"] = "download"
            write_json(path, listing)
            if done % 20 == 0:
                log(f"{source.SOURCE}: photos {done}/{min(len(todo), max_listings)} listings, "
                    f"ETA {(time.time() - started) / done * (min(len(todo), max_listings) - done) / 60:.1f} min")
    return max(0, len(todo) - max_listings)
