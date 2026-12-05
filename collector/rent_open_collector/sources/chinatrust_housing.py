"""中信房屋 (rent.cthouse.com.tw): rent_list.ashx + rent_detail.ashx JSON, plus the detail page's
「詳細資訊」 fragment for the site's own wording of its checkboxes. About 1 request per second.

The site aggregates partner listings: ids starting with "C" are 中信's own, "OH" are reposts of
住商不動產 (hbhousing). Reposts store blank numbers (management fee, balconies, rooms) as 0, so
there a 0 is read as "not stated" (null). 開伙 / 寵物 follow what the page prints (接受 / 不接受).
"""

from __future__ import annotations

import html
import re
import sys
import time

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
from ..listing_rules import (
    BUILDING_TYPES,
    deposit_months,
    number,
    parse_floor,
    parse_layout,
)
from .source_helpers import ALL_CITIES, UnavailableListings, district_in

SOURCE = "chinatrust-housing"
NAME = "中信房屋"
SITE = "https://rent.cthouse.com.tw"
PHOTO_HEADERS = {"Referer": f"{SITE}/"}
LIST_URL = f"{SITE}/api/rent_list.ashx"
DETAIL_URL = f"{SITE}/api/rent_detail.ashx"
PAGE_URL = f"{SITE}/housing/{{id}}.html"
FORM_HEADERS = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "X-Requested-With": "XMLHttpRequest"}
UNIT_TYPES = {"整層住家": "whole-unit", "獨立套房": "independent-suite", "分租套房": "shared-suite", "雅房": "room"}
SEARCH_UNIT_TYPES = ("整層住家", "獨立套房")
# the search arg names the city (臺 spelling) and its districts in words, so any city works
SUPPORTED_CITIES = ALL_CITIES
LIVE_VERIFIED_CITIES = frozenset({"臺北市", "新北市"})
SEARCH_BUILDINGS = ("電梯大樓", "華廈")  # elevator is a hard requirement; 公寓/透天厝 have none
OWN_PREFIX = "C"  # 中信's own listings; everything else is a partner repost
# Keys in the detail JSON we drop before saving: our own client info echoed back.
DROPPED_DETAIL_KEYS = ("post",)
DETAIL_ITEM = re.compile(r'<div class="rent_type_item[^"]*">(.*?)</div>', re.DOTALL)
DETAIL_FOREWORD = re.compile(r'詳細資訊</div>\s*<div class="detail__foreword[^"]*">(.*?)</div>', re.DOTALL)
STORE_NAME = re.compile(r'<span class="storeName">(.*?)</span>', re.DOTALL)
# Brand the page prints before the store name, by id prefix (used when the page fragment is missing).
BRANDS = {"OH": "住商不動產", "C": "中信房屋"}


def search_arg() -> str:
    max_total = max_monthly_total()
    return (f"{city()}-city/{'-'.join(search_districts())}-town/0-{max_total}-price/"
            f"{'-'.join(SEARCH_UNIT_TYPES)}-use/{'-'.join(SEARCH_BUILDINGS)}-category/")


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer=f"{SITE}/")


def post(http: PoliteClient, url: str, data: dict):
    response = http.post(url, data=data, headers=FORM_HEADERS)
    response.raise_for_status()
    return response


def plausible(item: dict) -> bool:
    """Drop what the search filters let through anyway (filtered again by criteria after build)."""
    max_total = max_monthly_total()
    rent = number(item.get("rent"))
    address_city = taiwan_regions.split_address(item.get("addr"))[0]
    district = district_in(item.get("addr"), city())
    return (item.get("type") in SEARCH_UNIT_TYPES and (rent is None or rent <= max_total)
            and address_city in (None, city())
            and (district is None or district in search_districts()))


def fetch_list() -> dict[str, dict]:
    http, arg = client(), search_arg()
    items: dict[str, dict] = {}
    page, total_pages, total = 1, 1, 0
    while page <= total_pages:
        data = post(http, LIST_URL, {"arg": arg, "page": page, "sort": 1}).json()
        if data.get("RS") != "OK":
            raise RuntimeError(f"{SOURCE}: list returned RS={data.get('RS')}")
        total, total_pages = int(data.get("total") or 0), int(data.get("totalpage") or 0)
        for item in data.get("data") or []:
            if plausible(item):
                items[str(item["house_id"])] = item
        log(f"{SOURCE}: list page {page}/{total_pages}, {total} results")
        if not data.get("data"):
            break
        page += 1
    write_json(list_snapshot(SOURCE), {"fetchedAt": now_iso(), "search": {"arg": arg}, "total": total, "items": items})
    return items


def page_fragments(page_html: str) -> dict:
    """Only the parts of the detail page we read: the 詳細資訊 rows, description and store name."""
    foreword = DETAIL_FOREWORD.search(page_html)
    store = STORE_NAME.search(page_html)
    return {"detailItems": [m.group(1) for m in DETAIL_ITEM.finditer(page_html)],
            "description": foreword.group(1) if foreword else None,
            "storeName": " ".join(strip_tags(store.group(1)).split()) if store else None}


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
            or raw.get("listItem", {}).get("rent") != item.get("rent")
        ):
            todo.append(listing_id)
    log(f"{SOURCE}: details pending {len(todo)}, this run {min(len(todo), max_details)}")
    http = client()
    started = time.time()
    for done, listing_id in enumerate(todo[:max_details], 1):
        detail = post(http, DETAIL_URL, {"house_id": listing_id}).json()
        page = http.get(PAGE_URL.format(id=listing_id)) if detail.get("RS") == "OK" else None
        if page is None or page.status_code == 404:
            log(f"{SOURCE}: {listing_id} unavailable (RS={detail.get('RS')}), skipped for {UnavailableListings.RETRY_DAYS} days")
            unavailable.mark(listing_id, snapshot["items"][listing_id])
            continue
        page.raise_for_status()
        unavailable.clear(listing_id)
        write_json(raw_dir(SOURCE) / f"{listing_id}.json", {
            "fetchedAt": now_iso(),
            "fetchedAtEpoch": time.time(),
            "listItem": snapshot["items"][listing_id],
            "detail": {k: v for k, v in detail.items() if k not in DROPPED_DETAIL_KEYS},
            "page": page_fragments(page.text),
        })
        if done % 10 == 0:
            eta = (time.time() - started) / done * (min(len(todo), max_details) - done)
            log(f"{SOURCE}: details {done}/{min(len(todo), max_details)}, ETA {eta / 60:.1f} min")
    return max(0, len(todo) - max_details)


def strip_tags(fragment: str | None) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment or "")).strip()


def labeled(fragments: list[str]) -> dict[str, str]:
    """「頂樓加蓋：否」 rows of the 詳細資訊 block -> {label: value}."""
    values: dict[str, str] = {}
    for fragment in fragments:
        label, sep, value = strip_tags(fragment).partition("：")
        if sep:
            values.setdefault(label.strip(), value.strip())
    return values




def management_fee(text: str | None, included_flag, area: float | None, own: bool) -> tuple[int | None, bool | None]:
    """'每戶每月1285(元)' / '2185' -> (fee, False); '每坪每月150(元)' -> 150 x 坪數.

    Reposts store a blank fee as '0' (one says 「管理費每坪150元」 in its text), so there 0 is unknown.
    """
    if included_flag == 1:
        return 0, True
    text = (text or "").strip()
    fee = number(text)
    if fee is None:
        return None, None
    if fee == 0:
        return (0, None) if own else (None, None)
    if "坪" in text:
        return (round(fee * area), False) if area else (None, False)
    return int(fee), False


def allowed(rows: dict[str, str], label: str, detail: dict, key: str) -> bool | None:
    """「開伙：接受／不接受」 as the page prints it; no row means not stated.

    Without the page fragment, fall back to the JSON checkbox (1 yes, 0 no, -1 not stated).
    """
    if rows:
        value = rows.get(label)
        return {"接受": True, "不接受": False}.get(value or "")
    return {1: True, 0: False}.get(detail.get(key))


def contact_name(page: dict, detail: dict, listing_id: str) -> str | None:
    """The store the page lists, e.g. 「住商不動產 仁愛光復加盟店」 on a repost."""
    if page.get("storeName"):
        return page["storeName"]
    if detail.get("ContactPerson"):
        return detail["ContactPerson"]
    brand = next((b for prefix, b in BRANDS.items() if listing_id.startswith(prefix)), None)
    return f"{brand} {detail['franchise_name']}" if brand and detail.get("franchise_name") else None


def positive_int(value) -> int | None:
    """Room/floor counts; reposts write '0' for blank."""
    found = number(str(value or ""))
    return int(found) if found else None


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw["detail"]
    page = raw.get("page") or {}
    listing_id = str(item["house_id"])
    own = listing_id.startswith(OWN_PREFIX)
    rows = labeled(page.get("detailItems") or [])

    address = detail.get("address") or item.get("addr") or ""
    district = district_in(address, city())
    lat, lng = number(str(detail.get("lat"))), number(str(detail.get("lng")))
    rent = detail.get("RentalFee") or number(item.get("rent"))
    area = detail.get("Footage") or number(item.get("size"))
    fee, fee_included = management_fee(detail.get("AdministrationFee"), detail.get("IsIncludeAdministrationFee"), area, own)
    deposit = detail.get("Deposite") or ""
    deposit_amount = number(deposit) if deposit.endswith("元") else None

    floor_number = positive_int(detail.get("floor") or item.get("floor"))
    total_floors = positive_int(detail.get("TotalStory") or item.get("floor_total"))
    floor_text = f"{floor_number}F/{total_floors or ''}F" if floor_number else ""
    floor = parse_floor(floor_text or None)
    floor["totalFloors"] = floor["totalFloors"] or total_floors
    # A 0 here is only trusted through the floor number (reposts print 「頂樓加蓋：否」 for a blank box).
    if detail.get("IsCoverTopFlow") == 1:
        floor["isRooftopAddition"] = True

    room, living, bath = (str(detail.get(k) or "").strip() for k in ("Room", "LivingRoom", "BathRoom"))
    layout_text = "".join(f"{value}{unit}" for value, unit in ((room, "房"), (living, "廳"), (bath, "衛浴"))
                          if value and value != "0") or (item.get("rooms") or "")
    layout = parse_layout(layout_text)
    layout["balconies"] = positive_int(detail.get("Balcony"))  # never 0: blank and "none" look the same
    if living == "0" and not own:
        layout["livingRooms"] = None

    unit_type = item.get("type") or (rows.get("型態") or "").partition(",")[0]
    building_type = BUILDING_TYPES.get(item.get("category") or (rows.get("型態") or "").partition(",")[2])
    parking = rows.get("車位")

    return {
        "id": f"{SOURCE}-{listing_id}",
        "source": SOURCE,
        "sourceListingId": listing_id,
        "url": PAGE_URL.format(id=listing_id),
        "title": detail.get("Name") or item.get("case_name"),
        "rawPath": str((raw_dir(SOURCE) / f"{listing_id}.json").relative_to(INSTANCE_DIR)),
        "listingStatus": "active" if detail.get("status", 1) == 1 and detail.get("Enable", 1) == 1 else "removed",
        "address": address,
        "district": district,
        "location": {"lat": lat, "lng": lng} if lat and lng else None,
        # the site only shows the road, and its pin is that road's geocode
        "locationPrecision": "exact" if re.search(r"\d+號", address) else "street",
        "locationSource": "chinatrust-housing-position" if lat and lng else None,
        "rentTwd": int(rent) if rent else None,
        "managementFeeTwd": fee,
        "managementFeeIncluded": fee_included,
        "parkingFeeTwd": None,
        "totalMonthlyTwd": int(rent + fee) if rent and fee is not None else None,
        "depositMonths": deposit_months(deposit) or (round(deposit_amount / rent, 1) if deposit_amount and rent else None),
        "unitKind": UNIT_TYPES.get(unit_type),
        "buildingType": building_type,
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        **layout,
        "areaPing": area,
        # one 「坪數」 with no breakdown; for 住商 reposts it equals 住商's 權狀 `area`
        "areaKind": "registered",
        "areaBreakdown": None,
        # 電梯大樓 always has one; 華廈 usually does but the site has no elevator field
        "hasElevator": True if building_type == "elevator-building" else None,
        "hasBalcony": True if layout["balconies"] else None,
        "hasKitchen": None,  # Jev reads it from the text; 可開伙 is the fallback
        "cookingAllowed": allowed(rows, "開伙", detail, "IsAllowCooking"),
        "furniture": [f for f in (rows.get("傢俱") or "").split("、") if f],
        "appliances": [a for a in (rows.get("設備") or "").split("、") if a],
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        "legalUse": None,  # not stated
        "buildingAgeYears": None,
        "facing": None,
        "nearestTransit": None,
        "petsAllowed": allowed(rows, "寵物", detail, "IsAllowPet"),
        "taxDeductible": None,
        "householdRegistrationAllowed": None,
        "parking": parking if parking and (own or parking != "無") else None,
        "minimumLease": rows.get("最短租期") if rows.get("最短租期") not in (None, "", "其它") else None,
        "decoration": None,
        "sourceTags": [t for t in (rows.get("生活機能") or "").split("、") if t],
        "posterKind": "agent",
        "postedAt": detail.get("OpenTime") if own else None,  # reposts get a fresh OpenTime every day
        "updatedAt": detail.get("UpdTime"),
        "contact": {
            "name": contact_name(page, detail, listing_id),
            "company": detail.get("com_name"),
            "phone": detail.get("ContactTel") or detail.get("franchise_tel"),
            "line": None,
        },
        "description": clean_text(detail.get("Description") or strip_tags(page.get("description"))),
        "jevInputs": {"layout": layout_text, "floor": floor_text},
        "photoUrls": [url for url in detail.get("imgs") or [] if url] or ([item["img"]] if item.get("img") else []),
    }
