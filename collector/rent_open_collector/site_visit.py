"""Flats you visited in person that no listing site carries (found on foot, by referral).

Each <instance>/data/site-visits/<id>.json is written by hand: the address, what you saw
(`facts`; anything not seen stays out and becomes "needs checking") and the photos you took,
which live in data/listing-photos/site-visit-<id>/. This turns it into a normal
listing, data/listings/site-visit/<id>.json, with the shared steps of the pipeline
(address lookup, commute estimate, criteria) but without Jev: the facts are first-hand.

  cd collector && uv run python -m rent_open_collector.site_visit

Not in `sources.SOURCES`: there is nothing to fetch, so the daily run leaves it alone.
A floor plan for the top view and 3D tour goes in data/floor-plans/site-visit-<id>.json
(docs/house-tour.md; a made-up example is in examples/site-visit/).
"""

from __future__ import annotations

from . import criteria, pipeline
from .common import DATA, PHOTOS_DIR, INSTANCE_DIR, log, out_dir, read_json, write_json

SOURCE = "site-visit"
NAME = "親自看房"
VISITS_DIR = DATA / "site-visits"
# what a listing site would state; a visit only fills in what we saw
EMPTY = {
    "url": None, "rentTwd": None, "managementFeeTwd": None, "managementFeeIncluded": False, "parkingFeeTwd": None,
    "totalMonthlyTwd": None, "depositMonths": None, "unitKind": None, "buildingType": None, "floor": None,
    "totalFloors": None, "rooms": None, "livingRooms": None, "bathrooms": None, "balconies": None, "areaPing": None,
    "areaKind": None, "hasElevator": None, "hasBalcony": None, "hasKitchen": None, "cookingAllowed": None,
    "furniture": [], "appliances": [], "legalUse": None, "buildingAgeYears": None, "facing": None,
    "nearestTransit": None, "sourceTags": [], "posterKind": None, "contact": None, "reviewNotes": [],
}


def build_one(visit: dict) -> dict:
    listing_id = f"{SOURCE}-{visit['id']}"
    path = out_dir(SOURCE) / f"{visit['id']}.json"
    facts = visit.get("facts", {})
    draft = {
        **EMPTY, "id": listing_id, "source": SOURCE, "sourceListingId": visit["id"], "listingStatus": "active",
        "title": visit["title"], "address": visit["address"], "district": visit.get("district"),
        "description": visit.get("description", ""), **facts,
    }
    if draft["totalMonthlyTwd"] is None and draft["rentTwd"] is not None:
        draft["totalMonthlyTwd"] = draft["rentTwd"] + (draft["managementFeeTwd"] or 0)
    listing = pipeline.finish(draft, {"fetchedAt": visit["addedAt"]}, read_json(path), client=None)
    # seen in person: the visit's facts win over what the shared rules derive (e.g. bed placement
    # and window air conditioner normally come from Jev reading the photos)
    listing.update(facts)
    photo_dir = PHOTOS_DIR / listing_id
    listing["photos"] = [
        {"sourceUrl": None, "localPath": str((photo_dir / p["file"]).relative_to(INSTANCE_DIR)),
         "capturedBy": SOURCE, "caption": p.get("caption")}
        for p in visit.get("photos", []) if (photo_dir / p["file"]).exists()
    ]
    listing["criteria"] = criteria.evaluate(listing)
    write_json(path, listing)
    return listing


def main() -> None:
    for path in sorted(VISITS_DIR.glob("*.json")):
        listing = build_one(read_json(path))
        log(f"{listing['id']}: {listing.get('location')} commute={listing.get('commute')} "
            f"photos={len(listing['photos'])} criteria={listing['criteria']}")


if __name__ == "__main__":
    main()
