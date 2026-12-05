"""591 租屋網: bff-house JSON API (list + detail), about 1 request per second."""

from __future__ import annotations

import re
import sys
import time
from datetime import datetime, timezone

from ..common import INSTANCE_DIR, PoliteClient, city, list_snapshot, log, max_monthly_total, now_iso, raw_dir, read_json, search_districts, write_json
from ..jev_text import clean_text
from ..listing_rules import BUILDING_TYPES, deposit_months, number, parse_floor, parse_layout
from .source_helpers import load_site_table

SOURCE = "rent-591"
NAME = "591 租屋網"
PHOTO_HEADERS = {"Referer": "https://rent.591.com.tw/"}
LIST_URL = "https://bff-house.591.com.tw/v3/web/rent/list"
DETAIL_URL = "https://bff-house.591.com.tw/v2/web/rent/detail"
PAGE_SIZE = 30
# regionid and section ids per city, from the site's own search filter; section ids are unique across cities
REGIONS = load_site_table(__file__, "rent_591_regions.json")
SUPPORTED_CITIES = frozenset(REGIONS)
LIVE_VERIFIED_CITIES = frozenset({"臺北市", "新北市"})
SECTION_NAMES = {number_: name for region in REGIONS.values() for name, number_ in region["sections"].items()}
PHOTO_SIZE = "!1000x.water2.jpg"
POSTER_KINDS = {1: "landlord", 2: "agent", 3: "agent"}


def search_params() -> dict[str, str]:
    max_total = max_monthly_total()
    region = REGIONS[city()]
    sections = sorted(region["sections"][d] for d in search_districts())
    return {
        "regionid": str(region["regionId"]),
        "section": ",".join(str(section) for section in sections),
        "kind": "1",  # 整層住家
        "price": f"0_{max_total}",
        "other": "lift",
    }


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer="https://rent.591.com.tw/")


def fetch_list() -> dict[str, dict]:
    http, search = client(), search_params()
    items: dict[str, dict] = {}
    first_row, total = 0, None
    while total is None or first_row < total:
        response = http.get(LIST_URL, params={**search, "firstRow": first_row}, headers={"device": "pc"})
        response.raise_for_status()
        data = response.json()["data"]
        total = int(str(data.get("total", "0")).replace(",", ""))
        for item in data.get("items", []):  # topData / recomData are ads; skip
            items[str(item["id"])] = item
        log(f"{SOURCE}: list rows {first_row}-{first_row + PAGE_SIZE} of {total}")
        if not data.get("items"):
            break
        first_row += PAGE_SIZE
    write_json(list_snapshot(SOURCE), {"fetchedAt": now_iso(), "search": search, "total": total, "items": items})
    return items


def fetch_details(max_details: int, refresh_hours: float) -> int:
    """Fetch up to max_details stale/new details; returns how many are still pending."""
    snapshot = read_json(list_snapshot(SOURCE))
    if not snapshot:
        sys.exit("run `list` first")
    stale_before = time.time() - refresh_hours * 3600
    todo = []
    for listing_id, item in snapshot["items"].items():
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
        response = http.get(DETAIL_URL, params={"id": listing_id}, headers={"device": "pc"})
        if response.status_code == 404:
            continue
        response.raise_for_status()
        write_json(raw_dir(SOURCE) / f"{listing_id}.json", {
            "fetchedAt": now_iso(),
            "fetchedAtEpoch": time.time(),
            "listItem": snapshot["items"][listing_id],
            "detail": response.json().get("data", {}),
        })
        if done % 25 == 0:
            eta = (time.time() - started) / done * (min(len(todo), max_details) - done)
            log(f"{SOURCE}: details {done}/{min(len(todo), max_details)}, ETA {eta / 60:.1f} min")
    return max(0, len(todo) - max_details)


def keyed(*sections) -> dict[str, str]:
    """Flatten 591's [{key, value}] blocks (old and new detail schemas)."""
    values: dict[str, str] = {}
    for section in sections:
        rows = section.get("data", []) if isinstance(section, dict) else (section or [])
        for row in rows:
            if isinstance(row, dict) and row.get("key") and row.get("value") not in (None, ""):
                values.setdefault(row["key"], str(row["value"]))
    return values


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw["detail"]
    listing_id = str(item["id"])
    info = keyed(detail.get("info"))
    information = keyed(detail.get("information") or detail.get("infoData") or {})
    house_info = keyed(detail.get("houseInfo") or {})
    cost = keyed(detail.get("cost") or detail.get("costData") or {})
    rent_calc = detail.get("rent_calculation_data") or {}
    position = detail.get("positionRound") or {}
    tags = [t.get("value") for t in detail.get("tags", []) if isinstance(t, dict)] or list(item.get("tags") or [])
    link = detail.get("linkInfo") or {}

    address = position.get("address") or (item.get("address") or "").replace("-", "")
    lat, lng = number(str(position.get("lat"))), number(str(position.get("lng")))  # sometimes 0,0

    rent = rent_calc.get("rent_price") or number(str(item.get("price")))
    manage_text = rent_calc.get("manage_fee_text") or cost.get("manageprice") or ""
    manage_included = True if "含" in manage_text else (False if number(manage_text) else None)
    manage_fee = 0 if manage_included else (rent_calc.get("manage_fee") or number(manage_text) or 0)
    if "管理費" in (cost.get("priceContainText") or rent_calc.get("price_contain_text") or ""):
        manage_included, manage_fee = True, 0

    floor_text = info.get("floor") or item.get("floor_name")
    floor = parse_floor(floor_text)
    layout_text = info.get("layout") or item.get("layoutStr") or ""
    layout = parse_layout(layout_text)
    if layout["balconies"] is None and information.get("balcony"):
        layout["balconies"] = int(number(information.get("balcony")) or 0)
    building_type = BUILDING_TYPES.get(info.get("shape", ""), info.get("shape") or None)
    lift = information.get("lift")
    has_elevator = True if (lift == "有" or "有電梯" in tags) else (False if building_type == "walk-up-apartment" or lift == "無" else None)
    cooking = True if "可開伙" in tags or house_info.get("cook") == "可開伙" else (False if house_info.get("cook") == "不可開伙" else None)
    legal_use = next(
        (row.get("value") for row in ((detail.get("infoData") or {}).get("data") or [])
         if isinstance(row, dict) and row.get("name") == "法定用途"),
        None,
    )
    subways = [c for g in position.get("data", []) for c in g.get("children", []) if c.get("type") == "subway"]
    nearest = min(subways, key=lambda c: c.get("distance", 1e9)) if subways else None
    posted = (detail.get("favData") or {}).get("posttime")

    return {
        "id": f"{SOURCE}-{listing_id}",
        "source": SOURCE,
        "sourceListingId": listing_id,
        "url": f"https://rent.591.com.tw/{listing_id}",
        "title": detail.get("title") or item.get("title"),
        "rawPath": str((raw_dir(SOURCE) / f"{listing_id}.json").relative_to(INSTANCE_DIR)),
        "listingStatus": "active" if detail.get("status", "open") == "open" else "removed",
        "address": address,
        "district": SECTION_NAMES.get(int(detail.get("sectionId") or item.get("sectionid") or 0)),
        "location": {"lat": lat, "lng": lng} if lat and lng else None,
        "locationPrecision": "exact" if re.search(r"\d+號", address or "") else "street",
        "locationSource": "591-position" if lat and lng else None,
        "rentTwd": int(rent) if rent else None,
        "managementFeeTwd": int(manage_fee) if manage_fee is not None else None,
        "managementFeeIncluded": manage_included,
        "parkingFeeTwd": rent_calc.get("carport_price") or None,
        "totalMonthlyTwd": int(rent + manage_fee) if rent else None,
        "depositMonths": deposit_months(detail.get("deposit") or cost.get("deposit")),
        # searched kind=1 (整層住家); the pipeline overrules shared flats posted as whole units
        "unitKind": "independent-suite" if "開放式" in layout_text else "whole-unit",
        "buildingType": building_type,
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        **layout,
        "areaPing": number(info.get("area")) or item.get("area"),
        "areaKind": "listed-usable",
        "areaBreakdown": {"buildingPingExcludingCommon": number(information.get("buildArea"))},
        "hasElevator": has_elevator,
        "hasBalcony": True if layout["balconies"] else (False if layout["balconies"] == 0 else None),
        "hasKitchen": None,  # Jev reads it from the text; 可開伙 is the fallback
        "cookingAllowed": cooking,
        "furniture": [f["name"] for f in (detail.get("service") or {}).get("facility", []) if f.get("active")],
        "appliances": [],
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        "legalUse": legal_use,
        "buildingAgeYears": number(information.get("age") or house_info.get("age")),
        "facing": information.get("direction") or house_info.get("direction"),
        "nearestTransit": {"name": nearest["name"], "meters": nearest.get("distance")} if nearest else None,
        "petsAllowed": True if "可養寵物" in tags else (False if house_info.get("pet") == "不可養寵物" else None),
        "taxDeductible": True if "可報稅" in tags else None,
        "householdRegistrationAllowed": True if ("可入籍" in tags or "可設籍" in tags) else None,
        "parking": rent_calc.get("carport_price_text"),
        "minimumLease": house_info.get("leaseTime") or keyed((detail.get("service") or {}).get("descData") or []).get("最短租期"),
        "decoration": information.get("decorate") or house_info.get("decorate"),
        "sourceTags": tags,
        "posterKind": POSTER_KINDS.get(link.get("role"), "other"),
        "postedAt": datetime.fromtimestamp(posted, timezone.utc).isoformat() if posted else None,
        "updatedAt": (detail.get("publish") or {}).get("updateTime") or item.get("refresh_time"),
        "contact": {
            "name": link.get("name"),
            "company": link.get("roleTxt"),
            "phone": link.get("mobile") or link.get("phone") or None,
            "line": link.get("line") or None,
        },
        "description": clean_text((detail.get("remark") or {}).get("content")),
        "jevInputs": {"layout": layout_text, "floor": floor_text or ""},
        "photoUrls": [re.sub(r"!.*$", "", url) + PHOTO_SIZE for url in item.get("photoList") or []],
    }
