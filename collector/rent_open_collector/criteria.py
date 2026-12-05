"""Check a normalized listing against config.json `criteria`.

Tri-state: a field that is null goes to `unknown` (needs a phone call or a
visit), never to `failed`.
"""

from __future__ import annotations

from .common import criteria as configured_criteria, person_ids

COMMUTE_REVIEW_MARGIN_MINUTES = 5
DEFAULT_UNIT_KINDS = ["whole-unit", "independent-suite"]
EXCLUSION_FLAGS = {
    "rooftop-addition": "isRooftopAddition",
    "basement": "isBasement",
    "sheet-metal-illegal-structure": "isSheetMetalStructure",
    "illegal-partition": "isIllegalPartition",
    "storefront": "isStorefront",
}


def evaluate(listing: dict, settings: dict | None = None, people: list[str] | None = None) -> dict:
    """Every criterion is optional: a missing or null setting is not checked."""
    hard = configured_criteria() if settings is None else settings
    people = person_ids() if people is None else people
    failed: list[str] = []
    unknown: list[str] = []

    def check(name: str, value, ok) -> None:
        if value is None:
            unknown.append(name)
        elif not ok(value):
            failed.append(name)

    commute = listing.get("commute") or {}
    limit = hard.get("maxCommuteMinutesEachPerson")
    if limit is not None:
        for person in people:
            minutes = commute.get(person)
            # Grid interpolation is only good to a few minutes: just over the
            # limit is "needs review", not a fail.
            if minutes is not None and limit < minutes <= limit + COMMUTE_REVIEW_MARGIN_MINUTES:
                unknown.append(f"commute-{person}")
            else:
                check(f"commute-{person}", minutes, lambda m: m <= limit)

    accepted_kinds = set(hard.get("acceptedUnitKinds") or [])
    if accepted_kinds:
        check("unit-kind", listing.get("unitKind"), lambda k: k in accepted_kinds)
    if hard.get("requireElevator"):
        check("elevator", listing.get("hasElevator"), bool)
    if hard.get("requireBalcony"):
        check("balcony", listing.get("hasBalcony"), bool)
    if hard.get("requireKitchen"):
        check("kitchen", listing.get("hasKitchen"), bool)
    # area as the listing states it (591 usable ping, agencies often 權狀);
    # a 樓中樓 has a second level, so it may be smaller on paper
    min_area = hard.get("minAreaPing")
    if min_area is not None:
        min_duplex = hard.get("minAreaPingDuplex") or min_area
        area, duplex = listing.get("areaPing"), listing.get("isDuplex")
        if area is not None and min_duplex <= area < min_area and duplex is not False:
            if duplex is None:
                unknown.append("area")
        else:
            check("area", area, lambda a: a >= min_area)
    # 1 bedroom + 1 living room with the bed out of sight from the front door,
    # judged from photos (source room counts are unreliable for small flats)
    if hard.get("requireSeparateBedroom"):
        check("separate-bedroom", listing.get("bedPlacement"), lambda p: p in ("separate-room", "loft"))
    # window-type AC: only a confident Jev "yes" fails; nothing goes to unknown
    if hard.get("rejectWindowAirConditioner") and listing.get("hasWindowAc"):
        failed.append("no-window-ac")
    max_total = hard.get("maxMonthlyTotalTwd")
    if max_total is not None:
        check("total-monthly-price", listing.get("totalMonthlyTwd"), lambda p: p <= max_total)
    for name in hard.get("excludeBuildingTypes") or []:
        check(f"not-{name}", listing.get(EXCLUSION_FLAGS[name]), lambda flag: not flag)
    # limited to one person or one gender (限女, 限單身 …) in a way the occupants do not fit:
    # a keyword match, so it is asked about rather than failed
    if listing.get("occupancyLimit") and not occupants_fit(listing["occupancyLimit"], hard.get("occupants")):
        unknown.append("occupancy")

    # 法定用途「商業用」or an office-only description is not a fail (many flats in
    # commercial zones are lived in), but it has to be asked about.
    if listing.get("nonResidentialUse"):
        unknown.append("residential-use")
    # the description quotes a clearly higher rent than the price field
    if listing.get("describedRentTwd"):
        unknown.append("price-check")
    # a street-level location makes the commute estimate rough near the limit
    if limit is not None and commute.get("approximate") and listing.get("locationPrecision") != "exact":
        for person in people:
            minutes = commute.get(person)
            if (minutes is not None and limit - COMMUTE_REVIEW_MARGIN_MINUTES < minutes <= limit
                    and f"commute-{person}" not in unknown):
                unknown.append(f"commute-{person}")

    return {"passes": not failed and not unknown, "failed": failed, "unknown": unknown}


def occupants_fit(limit: dict, occupants: dict | None) -> bool:
    """limit: {"maxPeople": int|None, "gender": "female"|"male"|None} from the listing text."""
    occupants = occupants or {}
    count = occupants.get("count")
    genders = set(occupants.get("genders") or [])
    if limit.get("maxPeople") and count and count > limit["maxPeople"]:
        return False
    if limit.get("gender") and genders and genders != {limit["gender"]}:
        return False
    return True
