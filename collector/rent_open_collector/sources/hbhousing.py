"""住商不動產: Nuxt SSR pages (list + detail) with the data embedded as __NUXT_DATA__.

robots.txt allows everything; we still stay at 1 request per second. The list
path filters at the source (districts by zip code, elevator buildings, price in
萬, 住宅 + 獨立套房); the list items are filtered again before fetching details.
Each raw file keeps the decoded list item and the decoded detail object only.
"""

from __future__ import annotations

import math
import re
import sys
import time
import urllib.parse

from .nuxt import decode_nuxt_data
from .. import taiwan_regions
from ..common import (
    INSTANCE_DIR,
    PoliteClient,
    city,
    max_monthly_total,
    list_snapshot,
    log,
    now_iso,
    raw_dir,
    read_json,
    search_districts,
    write_json,
)
from ..jev_text import clean_text
from ..listing_rules import number, parse_floor, parse_layout
from ..messages import note
from .source_helpers import ALL_CITIES, UnavailableListings, site_city_name

SOURCE = "hbhousing"
NAME = "住商不動產"
PHOTO_HEADERS = {"Referer": "https://www.hbhousing.com.tw/"}
BASE_URL = "https://www.hbhousing.com.tw"
# the list path is /renthouse/<city as the site writes it, 台北市>/<postal codes>; the site lists every city and county
SUPPORTED_CITIES = ALL_CITIES
LIVE_VERIFIED_CITIES = frozenset({"臺北市", "新北市"})
# 住宅 = whole flat, 獨立套房 = self-contained suite; 分租套房 / 雅房 are not searched
UNIT_KINDS = {"住宅": "whole-unit", "獨立套房": "independent-suite"}
BUILDING_STYLES = {"大樓": "elevator-building", "華廈": "mid-rise-with-elevator", "公寓": "walk-up-apartment",
                   "透天": "townhouse", "透天厝": "townhouse", "別墅": "townhouse"}
MAX_PAGES = 30
NO_PETS = re.compile(r"(?:不能|不可|禁止|禁)養寵物|寵物不可")




def page_data(html: str, key: str) -> dict | None:
    """The useAsyncData payload that has `key` (e.g. rentHouseData or rentDeposit)."""
    for value in (decode_nuxt_data(html).get("data") or {}).values():
        if isinstance(value, dict) and key in value:
            return value
    return None


# --- fetching -------------------------------------------------------------------

def max_total_twd() -> int:
    return max_monthly_total()


def list_path() -> str:
    zips = "-".join(taiwan_regions.zip_codes(city(), search_districts()))
    max_wan = math.ceil(max_total_twd() / 10000)  # the site filters rent in 萬元
    return f"/renthouse/{site_city_name(city())}/{zips}/elevator-mansion-style/{max_wan}-down-price/apartment-cottage-type"


def rent_twd(value) -> int | None:
    """Rent and deposit are given in 萬元 (3.95 -> 39500)."""
    return round(float(value) * 10000) if isinstance(value, (int, float)) and value > 0 else None


def item_district(item: dict) -> str | None:
    text = taiwan_regions.normalize(item.get("district") or item.get("doorplate") or "")
    return next((d for d in taiwan_regions.districts(city()) if text.startswith(d)), None)


def plausible(item: dict) -> bool:
    """Re-check the source filter: searched district, whole unit, rent within budget."""
    rent = rent_twd(item.get("rentPrice") or item.get("price"))
    return (item_district(item) in search_districts()
            and item.get("type") in UNIT_KINDS
            and rent is not None and rent <= max_total_twd())


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer=BASE_URL + "/")


def fetch_list() -> dict[str, dict]:
    http, path = client(), list_path()
    items: dict[str, dict] = {}
    total, skipped = None, 0
    for page in range(1, MAX_PAGES + 1):
        url = BASE_URL + urllib.parse.quote(path + (f"/{page}-page" if page > 1 else ""))
        response = http.get(url)
        response.raise_for_status()
        data = page_data(response.text, "rentHouseData") or {}
        total = data.get("cnts") or 0
        rows = data.get("rentHouseData") or []
        for item in rows:
            if plausible(item):
                items[str(item["sn"])] = item
            else:
                skipped += 1
        log(f"{SOURCE}: list page {page}, {len(rows)} rows, total {total}")
        if not rows or page * 10 >= total:
            break
    log(f"{SOURCE}: kept {len(items)}, skipped {skipped} outside districts, kinds or budget")
    write_json(list_snapshot(SOURCE), {"fetchedAt": now_iso(), "search": {"path": path}, "total": total, "items": items})
    return items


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
        raw = read_json(raw_dir(SOURCE) / f"{listing_id}.json")
        if (
            raw is None
            or raw.get("fetchedAtEpoch", 0) < stale_before
            or raw.get("listItem", {}).get("price") != item.get("price")
        ):
            todo.append(listing_id)
    log(f"{SOURCE}: details pending {len(todo)}, this run {min(len(todo), max_details)}")
    http = client()
    started = time.time()
    for done, listing_id in enumerate(todo[:max_details], 1):
        response = http.get(f"{BASE_URL}/detail", params={"sn": listing_id})
        detail = None
        if response.status_code != 404:
            response.raise_for_status()
            detail = page_data(response.text, "rentDeposit")
        if not detail or detail.get("sn") != listing_id:
            log(f"{SOURCE}: {listing_id} has no detail data (removed?); skipped for {UnavailableListings.RETRY_DAYS} days")
            unavailable.mark(listing_id, snapshot["items"][listing_id])
            continue
        unavailable.clear(listing_id)
        write_json(raw_dir(SOURCE) / f"{listing_id}.json", {
            "fetchedAt": now_iso(),
            "fetchedAtEpoch": time.time(),
            "listItem": snapshot["items"][listing_id],
            "detail": detail,
        })
        if done % 25 == 0:
            eta = (time.time() - started) / done * (min(len(todo), max_details) - done)
            log(f"{SOURCE}: details {done}/{min(len(todo), max_details)}, ETA {eta / 60:.1f} min")
    return max(0, len(todo) - max_details)


# --- normalize ------------------------------------------------------------------

def ping(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def yes_no(value) -> bool | None:
    """1/0 flags and 可/不可 texts; anything else is not stated."""
    if value in (1, True):
        return True
    if value in (0, False):
        return False
    if isinstance(value, str):
        if re.search(r"不可|不能|禁止|不接受|否", value):
            return False
        if re.search(r"可|是|接受", value):
            return True
    return None


def split_names(value) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if v]
    return [v for v in re.split(r"[,，、/\s]+", value or "") if v]


def management_fee(detail: dict, description: str, area: float | None) -> tuple[int | None, bool | None, bool, list[str]]:
    """(fee per month, included in rent, fee is known, review notes) from the fee field or the feature lines.

    A fee stated only per 坪 is not turned into a monthly amount: the estimate goes
    into a review note and the total stays unknown, so it is asked rather than rejected.
    """
    fee = number(str(detail.get("manageFee") or ""))
    unit = detail.get("managementFeeUnit2") or ""
    if fee and unit in ("", "每月", "月"):
        return int(fee), False, True, []
    if re.search(r"(?<!不)含管理費|管理費(?:已)?含|(?:免|無)管理費", description):
        return 0, True, True, []
    per_ping = re.search(r"管理費[^0-9，,。]{0,6}?每坪\s*([0-9]+)\s*元|管理費[^0-9，,。]{0,6}?([0-9]+)\s*元\s*/\s*坪", description)
    if per_ping:
        rate = int(per_ping.group(1) or per_ping.group(2))
        estimate = note("fee-per-ping-estimate", area=area, amount=round(rate * area)) if area else ""
        return None, False, False, [note("fee-per-ping", rate=rate, estimate=estimate)]
    monthly = re.search(r"管理費[^0-9，,。]{0,6}?([0-9][0-9,]*)\s*元", description)
    if monthly:
        return int(monthly.group(1).replace(",", "")), False, True, []
    # not stated; like 591, the total is the rent, but a managed building usually charges one
    managed = re.search(r"[^\s，,。、]{0,6}管理", description)
    notes = [note("fee-managed-building-not-stated", words=managed.group())] if managed else []
    return None, None, True, notes


def legal_use(use_type: str | None) -> str | None:
    """The page's 法定用途 is the detail `type` field (`landType` 住宅用地 is land zoning).

    listing_rules flags non-residential values (商業, 事務所, 工業 …) for review.
    """
    if not use_type:
        return None
    return "商業用" if use_type.startswith("商業") else use_type


def layout(detail: dict, item: dict) -> dict:
    """room/hall/bath; all three 0 means the layout is only in `special` (1+1房2廳1衛, OPEN/1衛)."""
    counts = {key: detail.get(field) if detail.get(field) is not None else item.get(field)
              for key, field in (("rooms", "room"), ("livingRooms", "hall"), ("bathrooms", "bath"))}
    if any(counts.values()):
        return counts
    special = detail.get("special") or item.get("special") or ""
    parsed = parse_layout(special)
    plus_rooms = re.search(r"(\d+)\+(\d+)房", special)  # 1+1房: a room plus a small extra room
    if plus_rooms:
        parsed["rooms"] = int(plus_rooms.group(1)) + int(plus_rooms.group(2))
    return {key: parsed[key] for key in counts}


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw["detail"]
    listing_id = str(detail.get("sn") or item["sn"])
    district = detail.get("district") or item_district(item)
    doorplate = detail.get("doorplate") or item.get("doorplate") or ""
    address = (detail.get("city") or site_city_name(city())) + (doorplate if doorplate.startswith(district or "-") else f"{district or ''}{doorplate}")
    lat, lng = detail.get("lat") or item.get("lat"), detail.get("lon") or item.get("lon")
    has_position = isinstance(lat, (int, float)) and isinstance(lng, (int, float)) and lat and lng

    use = legal_use(detail.get("type"))
    description = clean_text("\n".join(
        str(text) for text in [*(detail.get(f"emphasis{i}") for i in range(1, 6)), detail.get("featureDesc")]
        if text))
    area = ping(detail.get("area") or item.get("area"))
    rent = rent_twd(detail.get("rent") or item.get("rentPrice") or item.get("price"))
    deposit = rent_twd(detail.get("rentDeposit"))
    fee, fee_included, fee_known, notes = management_fee(detail, description, area)
    rooms = layout(detail, item)

    floor_text = f"{detail.get('floor') or item.get('floor') or ''}F/{detail.get('floorTotal') or item.get('floorTotal') or ''}F"
    floor = parse_floor(floor_text if floor_text != "F/F" else None)
    rooftop = yes_no(detail.get("isRooftopAddition"))
    if rooftop is not None:
        floor["isRooftopAddition"] = rooftop or floor["isRooftopAddition"]
    if ping(detail.get("basementArea")) is None and floor["floor"] is not None and floor["floor"] > 0:
        floor["isBasement"] = False

    style = detail.get("style") or item.get("style")
    building_type = BUILDING_STYLES.get(style or "")
    elevator = yes_no(detail.get("elevator_YN"))
    if elevator is None and building_type in ("elevator-building", "walk-up-apartment"):
        elevator = building_type == "elevator-building"
    main, accessory, common = ping(detail.get("mainArea")), ping(detail.get("affiliatedArea")), ping(detail.get("publicFacilityArea"))
    mrt = [m for m in ((detail.get("nearby") or {}).get("mrt") or []) if m.get("name")]
    nearest = min(mrt, key=lambda m: m.get("dis") if m.get("dis") is not None else 1e9) if mrt else None
    facing = "".join(f"{prefix}{side}" for prefix, side in (("座", detail.get("location1")), ("朝", detail.get("location2"))) if side)
    parking = "、".join(p for p in (detail.get("parking"), detail.get("parkingMethod")) if p)
    broker = detail.get("brokerCard") or {}
    phone = broker.get("mobile") or broker.get("tel")
    if phone and broker.get("ext"):
        phone = f"{phone} #{broker['ext']}"
    photos = [p.get("photoUrl") for p in detail.get("photos") or [] if p.get("photoUrl")]
    if detail.get("layoutPic"):
        photos.append(detail["layoutPic"])

    return {
        "id": f"{SOURCE}-{listing_id}",
        "source": SOURCE,
        "sourceListingId": listing_id,
        "url": f"{BASE_URL}/detail?sn={listing_id}",
        "title": detail.get("objName") or item.get("objName"),
        "rawPath": str((raw_dir(SOURCE) / f"{listing_id}.json").relative_to(INSTANCE_DIR)),
        "listingStatus": "active",
        "address": address,
        "district": district,
        "location": {"lat": lat, "lng": lng} if has_position else None,
        "locationPrecision": ("exact" if re.search(r"\d+號", address) else "street") if has_position else None,
        "locationSource": "hbhousing-position" if has_position else None,
        "rentTwd": rent,
        "managementFeeTwd": fee,
        "managementFeeIncluded": fee_included,
        "parkingFeeTwd": None,  # parking is rented separately; the price is only in free text
        "totalMonthlyTwd": rent + (fee or 0) if rent and fee_known else None,
        "depositMonths": round(deposit / rent, 1) if deposit and rent else None,
        "unitKind": UNIT_KINDS.get(detail.get("objType") or item.get("type") or ""),
        "buildingType": building_type,
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        **rooms,
        "balconies": None,  # only the registered 附屬建物 rows are given, not a count
        "areaPing": area,
        "areaKind": "registered",  # 建坪 = 權狀坪 incl. 公設
        "areaBreakdown": {
            "mainBuildingPing": main,
            "accessoryBuildingPing": accessory,
            "commonAreaPing": common,
            "buildingPingExcludingCommon": round(main + (accessory or 0), 2) if main else None,
        },
        "hasElevator": elevator,
        # a registered 陽台 row is a yes; no row is not a no (often left out, or unregistered)
        "hasBalcony": True if any("陽台" in (row.get("name") or "") for row in detail.get("affiliatedDetails") or []) else None,
        "hasKitchen": None,
        "cookingAllowed": yes_no(detail.get("cook")),
        "furniture": split_names(detail.get("furniture")),
        "appliances": split_names(detail.get("equipment")),
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        "legalUse": use,
        "buildingAgeYears": detail.get("age") if isinstance(detail.get("age"), (int, float)) else None,
        "facing": facing or None,
        "nearestTransit": {"name": nearest["name"], "meters": nearest.get("dis")} if nearest else None,
        "petsAllowed": yes_no(detail.get("pet")) if detail.get("pet") is not None else (False if NO_PETS.search(description) else None),
        "taxDeductible": None,
        "householdRegistrationAllowed": None,  # `registration` is 產權登記, not 設籍
        "parking": parking or None,
        "minimumLease": None,
        "decoration": None,
        "sourceTags": [],
        "posterKind": "agent",
        "postedAt": None,
        "updatedAt": item.get("modifiedDate"),
        "reviewNotes": notes,
        "contact": {
            "name": broker.get("name"),
            "company": " ".join(p for p in (broker.get("company"), broker.get("storeName")) if p) or None,
            "phone": phone,
            "line": broker.get("lineInviteUrl"),
        },
        "description": description,
        "jevInputs": {"layout": detail.get("special") or item.get("special") or "", "floor": floor_text if floor_text != "F/F" else ""},
        "photoUrls": photos,
    }
