"""臺北市社會住宅包租代管: GET /api/house (every listing at once) + SSR detail page.

The list is small (about 60 listings city-wide, all statuses), so one request
fetches everything and the search filter runs locally. Only 招租中 (status 0)
listings in the searched districts within budget get a detail fetch. The
detail page adds floor, rooms, building age, the operator and a checklist of
conditions (陽台, 可開伙) and equipment; it states no management fee, deposit
or description. robots.txt is a 404 (nothing disallowed).

The API reuses one lat/lng for unrelated addresses, so a coordinate shared by
listings with different addresses is dropped and the pipeline geocodes the
address instead. Detail pages that 404 are remembered in
data/cache/taipei-rental-management-unavailable.json and skipped for 7 days or
until their list entry changes.
"""

from __future__ import annotations

import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone

from ..common import max_monthly_total, INSTANCE_DIR, PoliteClient, list_snapshot, log, now_iso, raw_dir, read_json, search_districts, write_json
from ..listing_rules import BUILDING_TYPES, number, parse_floor, parse_layout
from ..messages import note
from .source_helpers import UnavailableListings, html_text

SOURCE = "taipei-rental-management"
NAME = "台北市包租代管"
BASE_URL = "https://leasing-and-management.udd.gov.taipei"
LIST_URL = f"{BASE_URL}/api/house"
DETAIL_URL = f"{BASE_URL}/house/{{id}}"
PHOTO_URL = f"{BASE_URL}/housephotos/{{name}}"
OPEN_STATUS = 0  # houseStatus: 0 招租中, 3 簽約中, 4 審查中
UNIT_KINDS = {"獨立套房": "independent-suite", "一房型": "whole-unit", "二房型": "whole-unit", "三房型以上": "whole-unit"}
FURNITURE = ("沙發", "床墊", "衣櫃", "床", "書桌", "桌椅")
APPLIANCES = ("電視", "冷氣", "洗衣機", "熱水器", "冰箱", "瓦斯", "第四台")
# Taipei City's own social-housing rental programme: it only has Taipei listings
SUPPORTED_CITIES = frozenset({"臺北市"})
LIVE_VERIFIED_CITIES = frozenset({"臺北市"})
TAIPEI = timezone(timedelta(hours=8))
CITY_PREFIX = re.compile(r"^\s*(?:臺北市|台北市)")

SUMMARY_START = '<div class="px-3 d-flex flex-column justify-content-between position-relative">'
INFO_START = '<div class="house-info-bg'
INFO_END = "所在位置"


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer=f"{BASE_URL}/")


def plausible(item: dict, districts: set[str], max_total: int) -> bool:
    """招租中, in a searched district, whole unit or independent suite, rent within budget."""
    return (
        item.get("houseStatus") == OPEN_STATUS
        and item.get("districtName") in districts
        and item.get("houseStyle") in UNIT_KINDS
        and isinstance(item.get("rent"), (int, float)) and 0 < item["rent"] <= max_total
    )


def street_address(item: dict) -> str:
    """The API address (half-width) without a leading 臺北市 / district, which some rows repeat."""
    # full-width digits (１１８巷) confuse the geocoder
    street = CITY_PREFIX.sub("", unicodedata.normalize("NFKC", item.get("address") or "")).strip()
    district = item.get("districtName") or ""
    return street.removeprefix(district).strip() if district else street


def shared_positions(every: list[dict]) -> dict[str, list[str]]:
    """id -> other ids whose identical lat/lng belongs to a different address (the site reuses pins)."""
    groups: dict[tuple, list[dict]] = {}
    for item in every:
        if item.get("lat") and item.get("lng"):
            groups.setdefault((round(item["lat"], 6), round(item["lng"], 6)), []).append(item)
    shared = {}
    for group in groups.values():
        for item in group:
            others = [str(o["id"]) for o in group
                      if o is not item and (o.get("districtName"), street_address(o)) != (item.get("districtName"), street_address(item))]
            if others:
                shared[str(item["id"])] = others
    return shared


def fetch_list() -> dict[str, dict]:
    response = client().get(LIST_URL)
    response.raise_for_status()
    every = response.json()
    max_total = max_monthly_total()
    districts = set(search_districts())
    items = {str(item["id"]): item for item in every if plausible(item, districts, max_total)}
    log(f"{SOURCE}: {len(every)} listings city-wide, {len(items)} open in searched districts within budget")
    write_json(list_snapshot(SOURCE), {
        "fetchedAt": now_iso(),
        "search": {"districts": sorted(districts), "maxRentTwd": max_total, "houseStatus": OPEN_STATUS},
        "total": len(every),
        "items": items,
        # coordinates the API reuses for different addresses, computed over the whole city list
        "sharedPositions": {listing_id: ids for listing_id, ids in shared_positions(every).items() if listing_id in items},
    })
    return items


def fragment(page: str, start: str, end: str) -> str:
    begin = page.find(start)
    if begin < 0:
        return ""
    stop = page.find(end, begin + len(start))
    return page[begin:stop if stop > 0 else None]


def fetch_details(max_details: int, refresh_hours: float) -> int:
    """Fetch up to max_details stale/new details; returns how many are still pending."""
    snapshot = read_json(list_snapshot(SOURCE))
    if not snapshot:
        sys.exit("run `list` first")
    stale_before = time.time() - refresh_hours * 3600
    shared = snapshot.get("sharedPositions") or {}
    unavailable = UnavailableListings(SOURCE)
    todo = []
    for listing_id, item in snapshot["items"].items():
        if unavailable.skip(listing_id, item):
            continue
        path = raw_dir(SOURCE) / f"{listing_id}.json"
        raw = read_json(path)
        if (
            raw is None
            or raw.get("fetchedAtEpoch", 0) < stale_before
            or raw.get("listItem", {}).get("rent") != item.get("rent")
        ):
            todo.append(listing_id)
        elif raw.get("listItem") != item or raw.get("positionSharedWith") != shared.get(listing_id):
            # list data changed but the detail is fresh: update locally, no request
            write_json(path, {**raw, "listItem": item, "positionSharedWith": shared.get(listing_id)})
    log(f"{SOURCE}: details pending {len(todo)}, this run {min(len(todo), max_details)}")
    http = client()
    started = time.time()
    for done, listing_id in enumerate(todo[:max_details], 1):
        response = http.get(DETAIL_URL.format(id=listing_id))
        if response.status_code == 404:
            unavailable.mark(listing_id, snapshot["items"][listing_id])
            continue
        response.raise_for_status()
        page = response.text
        unavailable.clear(listing_id)
        write_json(raw_dir(SOURCE) / f"{listing_id}.json", {
            "fetchedAt": now_iso(),
            "fetchedAtEpoch": time.time(),
            "listItem": snapshot["items"][listing_id],
            "positionSharedWith": shared.get(listing_id),
            "detail": {
                # status badge, title, address, rent, summary chips and the operator box
                "summaryHtml": fragment(page, SUMMARY_START, INFO_START),
                # 基本資訊 rows, 房屋條件 and 提供設備 checklists
                "infoHtml": fragment(page, INFO_START, INFO_END),
            },
        })
        if done % 25 == 0:
            eta = (time.time() - started) / done * (min(len(todo), max_details) - done)
            log(f"{SOURCE}: details {done}/{min(len(todo), max_details)}, ETA {eta / 60:.1f} min")
    return max(0, len(todo) - max_details)


def posted_at(value: str | None) -> str | None:
    """The API's naive local timestamp (up to 7 fractional digits) as ISO with +08:00."""
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?", value or "")
    return datetime.fromisoformat(match.group(1)).replace(tzinfo=TAIPEI).isoformat() if match else None


def info_rows(info_html: str) -> dict[str, str]:
    """基本資訊: <div class="col-6 text-body-secondary">key</div><div class="col-6">value</div>."""
    rows = re.findall(r'<div class="col-6 text-body-secondary">(.*?)</div>\s*<div class="col-6">(.*?)</div>', info_html, re.S)
    return {html_text(key, keep_lines=False): html_text(value, keep_lines=False) for key, value in rows if html_text(value, keep_lines=False)}


def checklist(info_html: str) -> dict[str, bool]:
    """房屋條件 / 提供設備 icons: house-info-icon = has it, house-info-icon-disabled = does not."""
    items = re.findall(
        r'class="col text-center align-middle (house-info-icon(?:-disabled)?)".*?'
        r'<div class="text-center fw-bold text-nowrap[^"]*">(.*?)</div>', info_html, re.S)
    return {html_text(label, keep_lines=False): kind == "house-info-icon" for kind, label in items}


def operator(summary_html: str) -> dict[str, str | None]:
    """The operator box: company, 物件編號, phone, office address (in that order)."""
    box = summary_html[summary_html.find("bg-light border"):] if "bg-light border" in summary_html else ""
    lines = [html_text(t, keep_lines=False) for t in re.findall(r"<div[^>]*>([^<]+)</div>", box) if html_text(t, keep_lines=False)]
    reference = next((l.split("：", 1)[1].strip() for l in lines if l.startswith("物件編號")), None)
    phone = next((l for l in lines if re.fullmatch(r"[\d()\-\s#轉]{8,}", l)), None)
    return {"company": lines[0] if lines else None, "reference": reference, "phone": phone}


def tri(flags: dict[str, bool], label: str) -> bool | None:
    """Checklist label: True if ticked, False if shown disabled, None if the page does not list it."""
    return flags.get(label)


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw.get("detail") or {}
    listing_id = str(item["id"])
    summary_html, info_html = detail.get("summaryHtml") or "", detail.get("infoHtml") or ""
    rows, flags = info_rows(info_html), checklist(info_html)
    contact = operator(summary_html)
    badge = re.search(r"rounded-pill\">\s*([^<]+?)\s*</div>", summary_html)
    status_text = badge.group(1) if badge else None

    district = item.get("districtName")
    street = street_address(item)
    address = f"臺北市{district}{street}" if district and street else street or None
    lat, lng = item.get("lat"), item.get("lng")
    if raw.get("positionSharedWith"):
        # the same pin is used for a different address: let the pipeline geocode ours
        lat = lng = None

    rent = item.get("rent")
    chips = [html_text(c, keep_lines=False) for c in re.findall(r'text-truncate\s*">(.*?)</div>', summary_html, re.S)]
    if rows.get("樓層數") and rows.get("總樓層數"):
        floor_text = f"{rows['樓層數'].removesuffix('樓')}/{rows['總樓層數']}"
    else:  # summary chip, e.g. "3/12樓"
        floor_text = next((c for c in chips if re.fullmatch(r"\S+/\d+樓", c)), "")
    floor = parse_floor(floor_text)
    layout_chip = next((c for c in chips if re.search(r"\d+房", c)), "")
    layout = parse_layout(layout_chip)
    for key, field in (("臥室數", "rooms"), ("廳數", "livingRooms"), ("衛浴數", "bathrooms")):
        if layout[field] is None and number(rows.get(key)) is not None:
            layout[field] = int(number(rows.get(key)))
    house_type = item.get("houseType") or rows.get("房屋型態")
    building_type = BUILDING_TYPES.get(house_type or "", house_type or None)
    has_elevator = True if house_type == "電梯大樓" else (False if house_type in ("公寓", "平房") else None)
    has_balcony = tri(flags, "陽台")
    if has_balcony is None and layout["balconies"] is not None:
        has_balcony = layout["balconies"] > 0
    parking = tri(flags, "車位")

    status_open = item.get("houseStatus") == OPEN_STATUS and status_text in (None, "招租中")
    tags = [label for label, on in flags.items() if on]
    if rows.get("可議價") == "是":
        tags.append("可議價")

    return {
        "id": f"{SOURCE}-{listing_id}",
        "source": SOURCE,
        "sourceListingId": listing_id,
        "url": DETAIL_URL.format(id=listing_id),
        "title": item.get("name"),
        "rawPath": str((raw_dir(SOURCE) / f"{listing_id}.json").relative_to(INSTANCE_DIR)),
        "listingStatus": "active" if status_open else "removed",
        "address": address,
        "district": district,
        "location": {"lat": lat, "lng": lng} if lat and lng else None,
        "locationPrecision": ("exact" if re.search(r"[\d０-９]+號", street) else "street") if lat and lng else None,
        "locationSource": "taipei-rental-management-position" if lat and lng else None,
        "rentTwd": int(rent) if rent else None,
        # the site states no management fee; leave the total unknown unless rent alone is over budget
        "managementFeeTwd": None,
        "managementFeeIncluded": None,
        "parkingFeeTwd": None,
        "totalMonthlyTwd": total_monthly(rent),
        "depositMonths": None,
        "unitKind": UNIT_KINDS.get(item.get("houseStyle") or ""),
        "buildingType": building_type,
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        **layout,
        "areaPing": item.get("numberOfPlain") or number(rows.get("面積")),
        # program listings give the registered (權狀) area, common areas included
        "areaKind": "registered",
        "areaBreakdown": None,
        "hasElevator": has_elevator,
        "hasBalcony": has_balcony,
        "hasKitchen": None,
        "cookingAllowed": tri(flags, "可開伙"),
        "furniture": [label for label in FURNITURE if flags.get(label)],
        "appliances": [label for label in APPLIANCES if flags.get(label)],
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        "legalUse": None,
        "buildingAgeYears": number(rows.get("屋齡")),
        "facing": None,
        "nearestTransit": None,
        "petsAllowed": None,
        "taxDeductible": None,
        # the program lets tenants register household and claim rent subsidy, but pages do not say so per listing
        "householdRegistrationAllowed": None,
        "parking": "有車位" if parking else ("無車位" if parking is False else None),
        "minimumLease": None,
        "decoration": None,
        "sourceTags": tags,
        "posterKind": "management-company",
        "postedAt": posted_at(item.get("dateOfCreated")),
        "updatedAt": None,
        "contact": {
            "name": None,
            "company": contact["company"],
            "phone": contact["phone"],
            "line": None,
        },
        "description": None,
        "reviewNotes": [note("fee-and-deposit-not-stated")],
        "jevInputs": {"layout": layout_chip or item.get("houseStyle") or "", "floor": floor_text},
        "photoUrls": [PHOTO_URL.format(name=name) for name in item.get("photos") or []],
    }


def total_monthly(rent) -> int | None:
    """Rent plus an unstated management fee: known only when rent alone is already over budget."""
    if not rent:
        return None
    max_total = max_monthly_total()
    return int(rent) if rent > max_total else None
