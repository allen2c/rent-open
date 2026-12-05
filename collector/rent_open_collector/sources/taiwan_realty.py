"""台灣房屋 (twhg.com.tw/rent): Nuxt SSR pages with the data embedded as __NUXT_DATA__.

The SSR pages are backed by wbe.twhg.com.tw/api, but robots.txt disallows that
host entirely (and /api/ on www), so we only fetch the www SSR pages, at most
1 request per second. The list path filters at the source (districts by zip
code, 住宅 usage, rent ceiling in 元); list items are checked again before any
detail is fetched. Each raw file keeps the list item and the decoded detail
object (`rentPageData.data`) only.
"""

from __future__ import annotations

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
from ..listing_rules import parse_floor, parse_layout
from ..messages import note
from .nuxt import decode_nuxt_data
from .source_helpers import UnavailableListings, load_site_table, site_city_name

SOURCE = "taiwan-realty"
NAME = "台灣房屋"
PHOTO_HEADERS = {"Referer": "https://www.twhg.com.tw/"}
BASE_URL = "https://www.twhg.com.tw"
# city slug and district codes from the site's own search form (its www entry script): postal codes,
# except that the districts of 新竹市 and 嘉義市 (which share one postal code) get codes of their own
CITIES = load_site_table(__file__, "taiwan_realty_regions.json")
SUPPORTED_CITIES = frozenset(CITIES)
LIVE_VERIFIED_CITIES = frozenset({"臺北市", "新北市"})
RESIDENTIAL_USAGE = 1  # usages: 1 住宅, 2 辦公, 3 店面, 4 土地, 5 農業, 6 工業, 7 其他, 8 車位
USAGE_NAMES = {1: "住宅", 2: "辦公", 3: "店面", 4: "土地", 5: "農業", 6: "工業", 7: "其他", 8: "車位"}
# kind codes from the site's search form: 1 公寓, 2 大樓, 3 套房, 4 華廈, 5 透天別墅
BUILDING_KINDS = {1: "walk-up-apartment", 2: "elevator-building", 4: "mid-rise-with-elevator", 5: "townhouse"}
KIND_NAMES = {1: "公寓", 2: "大樓", 3: "套房", 4: "華廈", 5: "透天別墅"}
SUITE_KIND = 3
APPLIANCES = re.compile(r"熱水器|冷氣|冰箱|電視|洗衣機|烘衣機|脫水機|瓦斯|爐|微波|烤箱|抽油煙|飲水|網路|第四台|電話|流理台")
KITCHEN = re.compile(r"流理台|瓦斯爐|電磁爐|廚")
NO_BALCONY = re.compile(r"(?:無|沒有|沒)(?:獨立|專屬)?陽台")
MAX_PAGES = 10
PER_PAGE = 20


# --- fetching -------------------------------------------------------------------

def max_total_twd() -> int:
    return max_monthly_total()


def list_path() -> str:
    site_city = CITIES[city()]
    zips = "-".join(sorted({site_city["zips"][d] for d in search_districts()}))
    return f"/rent/list/{site_city['slug']}/{zips}-zips/residential-usages/{max_total_twd()}down-price"


def page_data(html: str, key: str) -> dict | None:
    value = (decode_nuxt_data(html).get("data") or {}).get(key)
    return value if isinstance(value, dict) else None


def plausible(item: dict) -> bool:
    """Re-check the source filter: searched district, residential usage, rent within budget."""
    rent = item.get("current_price")
    return (taiwan_regions.normalize(item.get("zone") or "") in search_districts()
            and RESIDENTIAL_USAGE in (item.get("usages") or [])
            and isinstance(rent, (int, float)) and 0 < rent <= max_total_twd())


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer=BASE_URL + "/")


def fetch_list() -> dict[str, dict]:
    http, path = client(), list_path()
    items: dict[str, dict] = {}
    total, skipped = None, 0
    for page in range(1, MAX_PAGES + 1):
        response = http.get(BASE_URL + path, params={"page": page})
        response.raise_for_status()
        data = page_data(response.text, "getListData") or {}
        meta = data.get("meta") or {}
        total = meta.get("total") or 0
        rows = data.get("data") or []
        for item in rows:
            if plausible(item):
                items[str(item["mandate_number"])] = item
            else:
                skipped += 1
        log(f"{SOURCE}: list page {page}, {len(rows)} rows, total {total}")
        if not rows or page >= (meta.get("last_page") or 1):
            break
    log(f"{SOURCE}: kept {len(items)}, skipped {skipped} outside districts, usage or budget")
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
            or raw.get("listItem", {}).get("current_price") != item.get("current_price")
        ):
            todo.append(listing_id)
    batch = min(len(todo), max_details)
    log(f"{SOURCE}: details pending {len(todo)}, this run {batch}")
    http = client()
    started = time.time()
    for done, listing_id in enumerate(todo[:max_details], 1):
        response = http.get(f"{BASE_URL}/rent/{listing_id}")
        detail = None
        if response.status_code != 404:
            response.raise_for_status()
            detail = (page_data(response.text, "rentPageData") or {}).get("data")
        if not isinstance(detail, dict) or detail.get("mandate_number") != listing_id:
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
            eta = (time.time() - started) / done * (batch - done)
            log(f"{SOURCE}: details {done}/{batch}, ETA {eta / 60:.1f} min")
    return max(0, len(todo) - max_details)


# --- normalize ------------------------------------------------------------------

def yes_no(value) -> bool | None:
    """有/是 -> True, 無/否 -> False; '-', '' and anything else are not stated."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.startswith(("無", "否", "不")):
        return False
    if value.startswith(("有", "是")):
        return True
    return None


def floor_text(value: str | None) -> str | None:
    """'3-3/7樓' (from-to floor / total) and '3/7樓' -> '3F/7F' for parse_floor.

    A span of floors (1-2/5樓) keeps its lowest floor; B1 stays B1.
    """
    if not value or "/" not in value:
        return None
    current, _, total = value.partition("/")
    current = current.split("-")[0].strip()
    total = total.replace("樓", "").strip()
    if not current or not total:
        return None
    return f"{current}{'' if current.upper().startswith('B') else 'F'}/{total}F"


def building_age(text: str | None) -> float | None:
    """'50年2月' -> 50.2 years."""
    match = re.match(r"\s*(\d+)\s*年(?:\s*(\d+)\s*月)?", text or "")
    if not match:
        return None
    return round(int(match.group(1)) + int(match.group(2) or 0) / 12, 1)


def deposit_months(text: str | None) -> float | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*個?月", text or "")
    return float(match.group(1)) if match else None


def pets_allowed(restrictions: str) -> bool | None:
    if re.search(r"(?:不可|不能|禁止|禁)養?寵物|寵物不可", restrictions):
        return False
    if re.search(r"可養?寵物", restrictions):
        return True
    return None


def has_balcony(key_points: str, balconies) -> bool | None:
    """陽台 in the agent's key points (or a counted 陽台 in the layout) is a yes; 無陽台 is a no; else unknown."""
    if NO_BALCONY.search(key_points):
        return False
    if "陽台" in key_points or (isinstance(balconies, int) and balconies > 0):
        return True
    return None


def unit_kind(kind, title: str, layout: dict) -> str | None:
    """Agencies rent out whole registered units; a 套房 is a self-contained suite.

    A 套房 kind or 套房 in the title is a suite (大套房 is often listed as 1房1廳);
    a flat with a living room is a whole unit; anything else is left for review.
    """
    if kind == SUITE_KIND or "套房" in title:
        return "independent-suite"
    if kind in BUILDING_KINDS and layout.get("rooms") and layout.get("livingRooms"):
        return "whole-unit"
    return None


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw["detail"]
    listing_id = str(detail.get("mandate_number") or item["mandate_number"])
    district = detail.get("zone") or item.get("zone")
    address = detail.get("address") or f"{site_city_name(city())}{district or ''}{item.get('address') or ''}"
    coordinates = detail.get("coordinates") or {}
    lat, lng = coordinates.get("latitude"), coordinates.get("longitude")
    has_position = isinstance(lat, (int, float)) and isinstance(lng, (int, float)) and bool(lat and lng)

    title = detail.get("name") or item.get("name") or ""
    key_points = clean_text(detail.get("key_renting_point") or "")
    restrictions = (detail.get("usage_restrictions") or "").strip()
    # usage_restrictions (寵物 / 性別) is its own field; add it so the shared 限女/限單身 rule sees it
    description = "\n".join(p for p in (key_points, f"使用限制：{restrictions}" if restrictions else "") if p)
    rent = detail.get("current_price") or item.get("current_price")
    rent = int(rent) if isinstance(rent, (int, float)) and rent > 0 else None
    kind = detail.get("kind") if detail.get("kind") is not None else item.get("kind")
    usages = detail.get("usages") or item.get("usages") or []

    layout_text = detail.get("layout") or ""
    rooms = parse_layout(layout_text)
    if not layout_text:
        rooms = {"rooms": item.get("bedrooms"), "livingRooms": item.get("living_rooms"),
                 "bathrooms": item.get("bathrooms"), "balconies": None}

    raw_floor = detail.get("floor") or item.get("floor")
    floor_for_parse = floor_text(raw_floor)
    floor = parse_floor(floor_for_parse)
    rooftop = yes_no(detail.get("roof_build"))
    if rooftop is not None:
        floor["isRooftopAddition"] = rooftop or floor["isRooftopAddition"]

    notes: list[str] = []
    # 管委會 有 says the building has a management committee, not the fee; the fee is never given
    managed = yes_no(detail.get("management"))
    if managed:
        notes.append(note("fee-managed-building-not-stated", words="管委會：有"))
    if any(u != RESIDENTIAL_USAGE for u in usages):
        notes.append(note("use-site-usages", site=NAME, usages="、".join(USAGE_NAMES.get(u, str(u)) for u in usages)))
    if yes_no(detail.get("build_registration")) is False:
        notes.append(note("unregistered-building"))

    full = detail.get("full_building_ping") or item.get("full_building_ping")
    area = float(full) if isinstance(full, (int, float)) and full > 0 else None
    agent = detail.get("agent_details") or {}
    info, company = agent.get("info") or {}, agent.get("company") or {}
    department = company.get("department") or {}
    photos = [url for url in detail.get("images") or [] if isinstance(url, str) and url]
    if not photos:
        photos = [image.get("url") for image in item.get("images") or [] if image.get("url")]
    # 家具設備 is one list ('熱水器 / 椅子 / 冷氣機 / 流理台 / 其他'); split it into furniture and appliances
    equipment = [f for f in re.split(r"\s*[/,，、]\s*", detail.get("furniture") or "") if f and f not in ("-", "其他")]
    appliances = [f for f in equipment if APPLIANCES.search(f)]
    furniture = [f for f in equipment if f not in appliances]

    return {
        "id": f"{SOURCE}-{listing_id}",
        "source": SOURCE,
        "sourceListingId": listing_id,
        "url": f"{BASE_URL}/rent/{listing_id}",
        "title": title,
        "rawPath": str((raw_dir(SOURCE) / f"{listing_id}.json").relative_to(INSTANCE_DIR)),
        "listingStatus": "active",
        "address": address,
        "district": district,
        "location": {"lat": lat, "lng": lng} if has_position else None,
        "locationPrecision": ("exact" if re.search(r"\d+號", address) else "street") if has_position else None,
        "locationSource": "taiwan-realty-position" if has_position else None,
        "rentTwd": rent,
        "managementFeeTwd": None,
        "managementFeeIncluded": None,
        "parkingFeeTwd": None,
        # like 591 and hbhousing: no fee stated -> total is the rent, with a review note when managed
        "totalMonthlyTwd": rent,
        "depositMonths": deposit_months(detail.get("deposit")),
        "unitKind": unit_kind(kind, title, rooms),
        "buildingType": BUILDING_KINDS.get(kind),
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        "rooms": rooms["rooms"],
        "livingRooms": rooms["livingRooms"],
        "bathrooms": rooms["bathrooms"],
        "balconies": rooms.get("balconies"),
        "areaPing": area,
        "areaKind": "registered" if area else None,  # 坪數 = 建坪 (權狀, incl. 公設); no breakdown given
        "areaBreakdown": None,
        "hasElevator": yes_no(detail.get("has_elevator")),
        "hasBalcony": has_balcony(key_points, rooms.get("balconies")),
        # a listed 流理台 / 瓦斯爐 is a kitchen; its absence says nothing (the list is often empty)
        "hasKitchen": True if any(KITCHEN.search(f) for f in equipment) else None,
        "cookingAllowed": None,
        "furniture": furniture,
        "appliances": appliances,
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        "isDarkRoom": yes_no(detail.get("dark_room")),
        "legalUse": None,  # the site gives a usage category, not the registered 法定用途
        "buildingAgeYears": building_age(detail.get("house_year")),
        "facing": detail.get("orientation") or None,
        "nearestTransit": None,
        "petsAllowed": pets_allowed(restrictions),
        "taxDeductible": None,
        "householdRegistrationAllowed": None,
        "parking": detail.get("parking") or None,
        "minimumLease": None,
        "decoration": None,
        "sourceTags": [t for t in (KIND_NAMES.get(kind), restrictions) if t],
        "posterKind": "agent",
        "postedAt": None,
        "updatedAt": item.get("update_date"),
        "reviewNotes": notes,
        "contact": {
            # info.display false hides the agent; the store phone still reaches them
            "name": info.get("name") or None,
            "company": " ".join(p for p in (company.get("name"), department.get("name")) if p) or None,
            "phone": info.get("mobile") or department.get("phone") or None,
            "line": info.get("line_id") or None,
        },
        "description": description,
        "jevInputs": {"layout": layout_text, "floor": floor_for_parse or ""},
        "photoUrls": photos,
    }
