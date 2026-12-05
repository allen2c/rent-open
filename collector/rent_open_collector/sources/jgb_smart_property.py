"""JGB 智慧租屋: the cross-operator search API + SSR detail page.

JGB is a SaaS for rental management companies; www.jgbsmart.com/search lists
every operator's public listings. The search API (/api2/listings/search,
allowed by robots.txt) takes the city and a rent range, 30 items a page; a
Taipei search within budget was about 4 pages. District and unit kind are
filtered locally right after the list fetch: only 套房 or "N房…" specs in the
searched districts, never 雅房 / desk seats / co-living, and never the test
listings with a token rent (< 5,000). Listings the cache below marks as
unavailable or test data are left out of latest-list.json, so a build marks
an earlier copy removed.

The detail page /house/<code> (allowed) is a Vue page whose data sits in the
props of <estate-basic-info> and the per-space equipment components. We keep
only those props (unescaped strings), the equipment spaces and the contact,
never the whole page. The page gives no coordinates: the address (house
numbers masked with X) is cut before the first masked part and geocoded by the
pipeline. Pages that 404, have no listing data, or belong to an operator's test
account (company name test_...) are remembered in
data/cache/jgb-smart-property-unavailable.json and skipped for 7 days or until
their list entry changes.
"""

from __future__ import annotations

import html
import json
import re
import sys
import time

from .. import taiwan_regions
from ..common import INSTANCE_DIR, PoliteClient, city, list_snapshot, log, max_monthly_total, now_iso, raw_dir, read_json, search_districts, write_json
from ..listing_rules import BUILDING_TYPES, number, parse_floor, parse_layout
from ..messages import note
from .source_helpers import ALL_CITIES, UnavailableListings, site_city_name

SOURCE = "jgb-smart-property"
NAME = "JGB 智慧租屋"
BASE_URL = "https://www.jgbsmart.com"
SEARCH_URL = f"{BASE_URL}/api2/listings/search"
DETAIL_URL = f"{BASE_URL}/house/{{code}}"
# the search API takes the city name as the site writes it (台北市); JGB operators list all over Taiwan
SUPPORTED_CITIES = ALL_CITIES
LIVE_VERIFIED_CITIES = frozenset({"臺北市", "新北市"})
MIN_PLAUSIBLE_RENT = 5000  # below this the site holds test data (租金 100, 840) or bed prices
SHARED_KEYWORDS = re.compile(r"共居|共生|雅房|床位|分租")
TEST_COMPANY = re.compile(r"(?i)^\s*test")  # operators' sandbox accounts, e.g. test_company
TAX_YES, TAX_NO = re.compile(r"(?<![不無])(?:可|能)報稅"), re.compile(r"(?:不可|不能|無法)報稅")
REGISTRATION_YES = re.compile(r"(?<![不無])(?:可|能)(?:設籍|入籍)")
REGISTRATION_NO = re.compile(r"(?:不可|不能|無法)(?:設籍|入籍)")
# JGB 建築類型 -> schema buildingType (大樓 is JGB's word for an elevator building)
JGB_BUILDING_TYPES = {**BUILDING_TYPES, "大樓": "elevator-building", "透天": "townhouse"}
# props of <estate-basic-info> and friends that hold listing data (contact props are kept apart)
LISTING_PROPS = (
    "address", "community-name", "rent", "has-included-fees", "premises-use-for", "floors", "building-type",
    "pattern", "space-type", "layout", "size", "deposit", "check-in", "min-lease-period", "parking-space",
    "premises-age", "restrictions", "estate-direction", "is-registration", "ad-use-for", "fees-list",
    "fees-amount-list", "gallery", "common-community-list", "custom-community-list", "common-safety-list",
)
SPACE_PROPS = ("space-title", "space-count", "furniture-list", "appliance-list", "custom-list")


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer=f"{BASE_URL}/search")


def district_of(address: str | None) -> str | None:
    """'TW台北市中山區…' -> '中山區' when the address is in the searched city."""
    return taiwan_regions.district_of(address, city()) if address and re.match(r"^\s*(?:TW)?\s*\S{2}[市縣]", address) else None


def list_unit_kind(item: dict) -> str | None:
    """List spec -> unitKind: 套房 = independent suite, "2房1廳1衛" = whole unit, anything else = not wanted."""
    spec = (item.get("spec") or "").replace(" ", "")
    if spec == "套房":
        return "independent-suite"
    if re.match(r"\d+房", spec) and "雅房" not in spec:
        return "whole-unit"
    return None


def rent_of(item: dict) -> int | None:
    digits = re.sub(r"[^\d]", "", str(item.get("rent") or ""))
    return int(digits) if digits else None


def plausible(item: dict, districts: set[str], max_total: int) -> bool:
    """Residential, in a searched district, whole unit or suite, not co-living, real rent within budget."""
    rent = rent_of(item)
    return (
        item.get("premises_use_for") in (None, "residential")
        and district_of(item.get("address")) in districts
        and list_unit_kind(item) is not None
        and not SHARED_KEYWORDS.search(item.get("name") or "")
        and rent is not None and MIN_PLAUSIBLE_RENT <= rent <= max_total
    )


def is_test_company(company) -> bool:
    return isinstance(company, str) and bool(TEST_COMPANY.match(company))


def search_params(max_total: int, page: int) -> list[tuple[str, str]]:
    return [("size[]", "0"), ("size[]", "907500"), ("rent[]", "0"), ("rent[]", str(max_total)),
            ("country", "TW"), ("city", site_city_name(city())), ("queryFor", "listings"), ("page", str(page))]


def fetch_list() -> dict[str, dict]:
    max_total = max_monthly_total()
    districts = set(search_districts())
    http = client()
    every, page, last_page = [], 1, 1
    while page <= last_page:
        response = http.get(SEARCH_URL, params=search_params(max_total, page))
        response.raise_for_status()
        data = response.json()["data"]
        every.extend(data.get("list") or [])
        last_page = int((data.get("pageNav") or {}).get("last_page") or 1)
        page += 1
    items = {str(item["id"]): item for item in every if plausible(item, districts, max_total)}
    unavailable = UnavailableListings(SOURCE)
    skip = [listing_id for listing_id, item in items.items() if unavailable.skip(listing_id, item)]
    for listing_id in skip:
        del items[listing_id]
    log(f"{SOURCE}: {len(every)} listings in {city()} within budget, {len(items)} whole units/suites in searched districts"
        f" (left out {len(skip)} known unavailable or test data)")
    write_json(list_snapshot(SOURCE), {
        "fetchedAt": now_iso(),
        "search": {"city": site_city_name(city()), "districts": sorted(districts), "maxRentTwd": max_total},
        "total": len(every),
        "items": items,
    })
    return items


def code_of(item: dict) -> str:
    """The /house/<code> part of the list link (the id in URLs, e.g. 00227P)."""
    return (item.get("link") or "").rstrip("/").rsplit("/", 1)[-1]


def page_props(page: str) -> dict:
    """Listing props from the SSR page: first occurrence of each, equipment spaces in order, contact apart."""
    start = page.find("<estate-basic-info")
    if start < 0:
        return {}
    props: dict[str, str] = {}
    spaces: list[dict] = []
    contact: dict[str, str] = {}
    # the gallery and contact props come before <estate-basic-info>, the equipment spaces after it
    for match in re.finditer(r'\s:([\w-]+)="([^"]*)"', page):
        if match.group(1) in LISTING_PROPS:
            props.setdefault(match.group(1), html.unescape(match.group(2)))
    for match in re.finditer(r'\s:(contactor-name|compony-name|phone|line-id)="([^"]*)"', page):
        contact.setdefault(match.group(1), html.unescape(match.group(2)))
    for match in re.finditer(r'\s:([\w-]+)="([^"]*)"', page[start:]):
        name, value = match.group(1), html.unescape(match.group(2))
        if name in SPACE_PROPS:
            if name == "space-title":
                spaces.append({})
            if spaces and name not in spaces[-1]:
                spaces[-1][name] = value
    tel_links = list(dict.fromkeys(re.findall(r'href="tel:([^"]+)"', page)))
    return {
        "props": props,
        "spaces": spaces,
        "contact": {
            "name": parse_js(contact.get("contactor-name")),
            "company": parse_js(contact.get("compony-name")),
            # the operator's own phone comes first on the page, the manager's mobile after it
            "phone": parse_js(contact.get("phone")) or (tel_links[0] if tel_links else None),
            "line": parse_js(contact.get("line-id")),
        },
    }


def fetch_details(max_details: int, refresh_hours: float) -> int:
    """Fetch up to max_details stale/new details; returns how many are still pending."""
    snapshot = read_json(list_snapshot(SOURCE))
    if not snapshot:
        sys.exit("run `list` first")
    stale_before = time.time() - refresh_hours * 3600
    unavailable = UnavailableListings(SOURCE)
    todo = []
    for listing_id, item in snapshot["items"].items():
        if unavailable.skip(listing_id, item):
            continue
        path = raw_dir(SOURCE) / f"{listing_id}.json"
        raw = read_json(path)
        if raw is None or raw.get("fetchedAtEpoch", 0) < stale_before or raw.get("listItem", {}).get("rent") != item.get("rent"):
            todo.append(listing_id)
        elif raw.get("listItem") != item:
            # list data changed but the detail is fresh: update locally, no request
            write_json(path, {**raw, "listItem": item})
    log(f"{SOURCE}: details pending {len(todo)}, this run {min(len(todo), max_details)}")
    http = client()
    started = time.time()
    for done, listing_id in enumerate(todo[:max_details], 1):
        item = snapshot["items"][listing_id]
        response = http.get(DETAIL_URL.format(code=code_of(item)))
        detail = page_props(response.text) if response.status_code == 200 else {}
        test_data = is_test_company((detail.get("contact") or {}).get("company"))
        if response.status_code == 404 or (response.status_code == 200 and not detail.get("props")) or test_data:
            unavailable.mark(listing_id, item, "test-data" if test_data else "unavailable")
            # out of latest-list too, so the build marks an earlier copy removed
            snapshot["items"].pop(listing_id, None)
            write_json(list_snapshot(SOURCE), snapshot)
            continue
        response.raise_for_status()
        unavailable.clear(listing_id)
        write_json(raw_dir(SOURCE) / f"{listing_id}.json", {
            "fetchedAt": now_iso(),
            "fetchedAtEpoch": time.time(),
            "listItem": item,
            "detail": detail,
        })
        if done % 25 == 0:
            eta = (time.time() - started) / done * (min(len(todo), max_details) - done)
            log(f"{SOURCE}: details {done}/{min(len(todo), max_details)}, ETA {eta / 60:.1f} min")
    return max(0, len(todo) - max_details)


# --- normalize -------------------------------------------------------------------


def parse_js(value: str | None):
    """A Vue prop value: JSON, or a JS object literal with bare keys and trailing commas."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # quote bare keys outside strings, drop trailing commas
    parts = re.split(r'("(?:[^"\\]|\\.)*")', text)
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r"([{,]\s*)([A-Za-z_]\w*)\s*:", r'\1"\2":', parts[i])
        parts[i] = re.sub(r",(\s*[}\]])", r"\1", parts[i])
    try:
        return json.loads("".join(parts))
    except json.JSONDecodeError:
        return None


def street_address(address: str | None) -> str | None:
    """'TW台北市中山區民生東一段XX號11樓之1' -> '臺北市中山區民生東一段' (cut before masked numbers)."""
    text = re.sub(r"^TW", "", (address or "").strip())
    text = re.sub(r"^\s*(\S{2}[市縣])", lambda m: taiwan_regions.normalize(m.group(1)), text)
    # operators drop the 路 in road sections ('民生東一段'): the geocoder needs it
    text = re.sub(r"(?<![路街道])([東西南北])([一二三四五六七八])段", r"\1路\2段", text)
    masked = re.search(r"[\dXx]*[Xx]", text)
    if masked:
        text = text[:masked.start()]
        # drop a dangling 之 / unit word left by the cut, e.g. '四維路52巷12之' -> '四維路52巷'
        text = re.sub(r"\d+之?$", "", text)
    return text.strip() or None


def fee(fees: dict, amounts: dict, name: str) -> tuple[int | None, bool | None]:
    """(monthly amount, included in rent) for one fee; (None, None) when the site does not say."""
    entry = fees.get(name) or {}
    if entry.get("rent_include"):
        return None, True
    # fees-amount-list has "TWD 1,400.00", fees-list a bare "1400"
    amount = number((amounts.get(name) or {}).get("amount")) or number(str(entry.get("amount") or ""))
    if amount and entry.get("unit") in (None, "month"):
        return int(amount), False
    return None, None


def flag(value) -> bool | None:
    return True if value == "y" else (False if value == "n" else None)


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw.get("detail") or {}
    listing_id = str(item["id"])
    props = {name: parse_js(value) for name, value in (detail.get("props") or {}).items()}
    spaces = detail.get("spaces") or []
    contact = detail.get("contact") or {}
    restrictions = props.get("restrictions") or {}
    title = item.get("name")

    address = street_address(props.get("address") or item.get("address"))
    district = district_of(props.get("address") or item.get("address"))

    rent = rent_of({"rent": (props.get("rent") or {}).get("amount")}) or rent_of(item)
    fees, amounts = props.get("fees-list") or {}, props.get("fees-amount-list") or {}
    management_fee, management_included = fee(fees, amounts, "管理費")
    parking_fee, _ = fee(fees, amounts, "車位管理費")
    max_total = max_monthly_total()
    if not rent:
        total = None
    elif management_included:
        total = rent
    elif management_fee is not None:
        total = rent + management_fee
    else:  # fee unstated: known only when rent alone is already over budget
        total = rent if rent > max_total else None

    floors = props.get("floors") or {}
    current = str(floors.get("current") or "")
    current = f"B{current[1:]}" if re.fullmatch(r"-\d+", current) else current  # basement floors are negative
    floor_text = f"{current}/{floors.get('total')}樓" if current and floors.get("total") else ""
    floor = parse_floor(floor_text)

    pattern = props.get("pattern") or item.get("spec") or ""
    layout = parse_layout(pattern.replace(" ", ""))
    stated_layout = props.get("layout") or {}
    if layout["rooms"] is None and stated_layout.get("rooms"):
        layout["rooms"] = int(stated_layout["rooms"])
    if layout["bathrooms"] is None and stated_layout.get("bathrooms") is not None and pattern.strip() == "套房":
        layout["bathrooms"] = int(stated_layout["bathrooms"])
    space_titles = [s.get("space-title") and parse_js(s["space-title"]) for s in spaces]
    balcony_spaces = [s for s, t in zip(spaces, space_titles) if t and "陽台" in t]
    if balcony_spaces and layout["balconies"] is None:
        layout["balconies"] = sum(int(parse_js(s.get("space-count")) or 1) for s in balcony_spaces)

    building = props.get("building-type") or ""
    building_type = JGB_BUILDING_TYPES.get(building)
    community = props.get("common-community-list") or []
    lift = any(entry.get("itemKey") == "lift" for entry in community)
    # only the ticked 電梯 says yes (大樓 alone does not: 57602 is 大樓 with no lift ticked);
    # a walk-up 公寓 (≤ 5 floors) or a 透天 without the tick says no; anything else is unknown
    if lift:
        has_elevator = True
    elif (building == "公寓" and floor["totalFloors"] and floor["totalFloors"] <= 5) or building == "透天":
        has_elevator = False
    else:
        has_elevator = None
    if building == "公寓" and (lift or (floor["totalFloors"] or 0) > 5):
        building_type = None  # 公寓 with a lift or over 5 floors contradicts itself

    furniture, appliances = [], []
    for space in spaces:
        furniture += [e.get("itemText") for e in parse_js(space.get("furniture-list")) or [] if e.get("itemText")]
        appliances += [e.get("itemText") for e in parse_js(space.get("appliance-list")) or [] if e.get("itemText")]
    has_kitchen = True if "廚" in pattern or any(t and "廚房" in t for t in space_titles) else None

    description = "\n".join(text for text in (restrictions.get("trafficAdditional"), restrictions.get("sourceAdditional"),
                                              restrictions.get("conventionAdditional")) if text) or None
    unit_kind = list_unit_kind({"spec": pattern}) or list_unit_kind(item)
    if SHARED_KEYWORDS.search(f"{title or ''} {description or ''}"):
        unit_kind = "room"  # co-living beds and rooms posted with the whole flat's layout

    mrt = restrictions.get("mrt") or []
    stations = [station for line in mrt for station in line.get("stations") or []]
    direction = props.get("estate-direction") or {}
    facing = (direction.get("labelsDirection") or {}).get(direction.get("direction") or "")
    lease = props.get("min-lease-period") or {}
    minimum_lease = (lease.get("minLeaseLabel") or {}).get(str(lease.get("minLease"))) if lease.get("minLease") else None
    parking = (props.get("parking-space") or {})
    size = props.get("size") or item.get("size") or ""
    area = re.search(r"([\d.]+)\s*坪", size)
    deposit = props.get("deposit")

    notes = []
    if total is None and rent and rent <= max_total:
        notes.append(note("fee-not-stated-ask-operator"))
    if (floors.get("total") or 0) and building == "公寓" and building_type is None:
        notes.append(note("building-type-walk-up-mismatch", floors=floors.get("total")))

    if is_test_company(contact.get("company")):  # fetch_details drops these; kept for raws fetched earlier
        notes.append(note("operator-test-account", company=contact["company"]))
    other_fees = [f"{name} {amount:,}" for name in ("清潔費", "雜費") if (amount := fee(fees, amounts, name)[0])]
    if other_fees:
        notes.append(note("fee-other-monthly", fees="、".join(other_fees)))

    if (props.get("building-type") or "") == "大樓" and not lift:
        notes.append(note("elevator-not-ticked"))
    text = f"{title or ''}\n{description or ''}"
    tax_deductible = False if TAX_NO.search(text) else (True if TAX_YES.search(text) else None)
    registration = False if REGISTRATION_NO.search(text) else (True if REGISTRATION_YES.search(text) else None)

    included = [name for name, entry in fees.items() if (entry or {}).get("rent_include")]
    tags = [f"含{name}" for name in included]

    return {
        "id": f"{SOURCE}-{listing_id}",
        "source": SOURCE,
        "sourceListingId": listing_id,
        "url": DETAIL_URL.format(code=code_of(item)),
        "title": title,
        "rawPath": str((raw_dir(SOURCE) / f"{listing_id}.json").relative_to(INSTANCE_DIR)),
        "listingStatus": "active",
        "address": address,
        "district": district,
        # the page has no coordinates (its map is a Google embed of the address): the pipeline geocodes
        "location": None,
        "locationPrecision": None,
        "locationSource": None,
        "rentTwd": rent,
        "managementFeeTwd": management_fee,
        "managementFeeIncluded": management_included,
        "parkingFeeTwd": parking_fee,
        "totalMonthlyTwd": total,
        "depositMonths": float(deposit) if isinstance(deposit, (int, float)) and deposit > 0 else None,
        "unitKind": unit_kind,
        "buildingType": building_type,
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        **layout,
        "areaPing": float(area.group(1)) if area and float(area.group(1)) > 0 else None,
        # the site shows one 面積 without saying 權狀 or 室內; treat it like 591's listed area
        "areaKind": "listed-usable",
        "areaBreakdown": None,
        "hasElevator": has_elevator,
        "hasBalcony": True if balcony_spaces else None,
        "hasKitchen": has_kitchen,
        "cookingAllowed": flag(restrictions.get("cookingLimit")),
        "furniture": list(dict.fromkeys(furniture)),
        "appliances": list(dict.fromkeys(appliances)),
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        "legalUse": props.get("ad-use-for") or None,
        "buildingAgeYears": props.get("premises-age") if isinstance(props.get("premises-age"), (int, float)) else None,
        "facing": facing or None,
        "nearestTransit": {"name": f"{stations[0]}站", "meters": None} if stations else None,
        "petsAllowed": flag(restrictions.get("petLimit")),
        # no 報稅／設籍 fields on the site; only an explicit sentence in the description counts
        "taxDeductible": tax_deductible,
        "householdRegistrationAllowed": registration,
        "parking": "有車位" if parking.get("car") else None,
        "minimumLease": minimum_lease,
        "decoration": None,
        "sourceTags": tags,
        "posterKind": "management-company",
        "postedAt": None,
        "updatedAt": None,
        "contact": {
            "name": contact.get("name"),
            "company": contact.get("company"),
            "phone": contact.get("phone"),
            "line": contact.get("line"),
        },
        "description": description,
        "reviewNotes": notes,
        "jevInputs": {"layout": pattern, "floor": floor_text},
        "photoUrls": [photo["img"] for photo in props.get("gallery") or [] if photo.get("img")],
    }
