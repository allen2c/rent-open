"""信義房屋 (sinyi.com.tw/rent): server-rendered HTML list and detail pages, about 1 request per second.

robots.txt allows everything except /sidredirect and /businesscard, which we never request.
Raw files keep only the detail-page fragments that hold listing data, not whole pages.
"""

from __future__ import annotations

import re
import sys
import time

from .. import taiwan_regions
from ..common import INSTANCE_DIR, PoliteClient, city, list_snapshot, log, max_monthly_total, now_iso, raw_dir, read_json, search_districts, write_json
from ..listing_rules import deposit_months, number, parse_floor
from ..messages import note
from .source_helpers import UnavailableListings, district_in, html_text as text

SOURCE = "sinyi"
NAME = "信義房屋"
SITE = "https://www.sinyi.com.tw/rent/"
DETAIL_URL = SITE + "houseno/{}"
# the site's city slugs (its /rent/ city menu); districts are searched by postal code.
# 新竹市 and 嘉義市 share one postal code across their districts, so there the whole city is searched.
CITY_SLUGS = {"臺北市": "Taipei", "新北市": "NewTaipei", "基隆市": "Keelung", "桃園市": "Taoyuan", "新竹市": "Hsinchu",
              "新竹縣": "HsinchuCounty", "苗栗縣": "Miaoli", "臺中市": "Taichung", "彰化縣": "Changhua", "南投縣": "Nantou",
              "雲林縣": "Yunlin", "嘉義市": "Chiayi", "嘉義縣": "ChiayiCounty", "臺南市": "Tainan", "高雄市": "Kaohsiung",
              "屏東縣": "Pingtung", "宜蘭縣": "Yilan", "花蓮縣": "Hualien", "臺東縣": "Taitung", "澎湖縣": "Penghu",
              "金門縣": "Kinmen"}  # no 連江縣 on the site
SUPPORTED_CITIES = frozenset(CITY_SLUGS)
LIVE_VERIFIED_CITIES = frozenset({"臺北市", "新北市"})
# Searched one use at a time so each item records what the site calls it.
# rent2 分租套房 and rent3 雅房 are rooms in shared flats and are not searched.
USES = {"house": "whole-unit", "rent1": "independent-suite"}  # 整層住家, 獨立套房
# t2 = 電梯華廈大樓 (t1 公寓 is walk-up by definition; t3 多層樓 and t4 透天 have no lifted flats here)
BUILDING_TYPE_FILTER = "t2"
MAX_PAGES = 20  # the pager links to thousands of pages; we stop at the result count
# removed listings (404 / no detail page) are skipped until their list entry changes or this many days pass
BUILDING_TYPES = {"大樓": "elevator-building", "華廈": "mid-rise-with-elevator",
                  "公寓": "walk-up-apartment", "透天": "townhouse", "別墅": "townhouse"}
PARTIAL_RENTAL_RATIO = 0.5  # 出租坪數 below half of 權狀坪數 means part of a flat is let
YES_NO = {"可": True, "有": True, "不可": False, "無": False}


def search_path(use: str) -> str:
    max_total = max_monthly_total()
    zips = "-".join(taiwan_regions.zip_codes(city(), search_districts()))
    return f"list/{CITY_SLUGS[city()]}-city/{zips}-zip/{use}-use/{BUILDING_TYPE_FILTER}-type/0-{max_total}-price/"


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer=SITE)


def between(page: str, start: str, end: str) -> str | None:
    """The fragment from `start` up to (not including) the next `end`, or None."""
    i = page.find(start)
    if i < 0:
        return None
    j = page.find(end, i + len(start))
    return page[i:j] if j >= 0 else None


def parse_card(card: str) -> dict:
    def first(pattern: str) -> str | None:
        match = re.search(pattern, card, flags=re.S)
        return text(match.group(1)) if match else None

    price = first(r'class="price_new"><span class="num">([^<]*)')
    area = first(r'<span class="num">([\d.]+)</span>\s*坪')
    location_text = first(r'class="num num-text">([^<]*)') or ""
    return {
        "id": first(r'id="search_result_(\w+)"'),
        "title": first(r'class="item_title"[^>]*>([^<]*)'),
        "buildingName": first(r'class="phone-building-name">([^<]*)') or None,
        "address": location_text.split("/")[-1].strip() or None,
        "price": int(price.replace(",", "")) if price else None,
        "areaPing": float(area) if area else None,
        "floor": first(r'<span class="num">([^<]*)</span>\s*樓'),
        "layout": first(r"<span class='num'>([^<]*)</span>"),
        "updatedAt": first(r'class="gray-date-1">([^<]*)'),
        "tags": re.findall(r'class="detail_tag"[^>]*>([^<]*)<', card),
        "photoCount": int(first(r'class="img_count_txt">(\d+)') or 0),
    }


def fetch_list() -> dict[str, dict]:
    http = client()
    items: dict[str, dict] = {}
    searches = {}
    for use in USES:
        path = searches[use] = search_path(use)
        found: dict[str, dict] = {}
        for page_number in range(1, MAX_PAGES + 1):
            response = http.get(SITE + path + ("index.html" if page_number == 1 else f"{page_number}.html"))
            response.raise_for_status()
            page = response.text
            count = re.search(r'id="search_result_count"[^>]*>\s*共有\s*<div class="num">([\d,]+)', page)
            total = int(count.group(1).replace(",", "")) if count else 0
            new = 0
            for card in re.split(r'(?=<div id="search_result_\w+" class="search_result_item")', page)[1:]:
                item = parse_card(card.split("<!-- .search_result_item -->")[0])
                if item["id"] and item["id"] not in found:
                    found[item["id"]] = item
                    new += 1
            log(f"{SOURCE}: {use} list page {page_number}, {len(found)} of {total}")
            if not count:
                log(f"{SOURCE}: WARNING {use} page {page_number} has no result count; the list may be incomplete")
            if not new or len(found) >= total:
                break
        else:
            log(f"{SOURCE}: WARNING {use} stopped at {MAX_PAGES} pages with {len(found)} of {total}; raise MAX_PAGES")
        if count and len(found) < total:
            log(f"{SOURCE}: WARNING {use} found {len(found)} of {total} listings")
        for listing_id, item in found.items():  # a listing can be filed under both uses
            items.setdefault(listing_id, {**item, "uses": []})["uses"].append(use)
    write_json(list_snapshot(SOURCE), {"fetchedAt": now_iso(), "search": searches, "total": len(items), "items": items})
    return items


def detail_fragments(page: str) -> dict | None:
    """Keep only the parts of a detail page we parse; None when the listing is gone."""
    title = re.search(r'<h1 class="product-title">(.*?)</h1>', page, flags=re.S)
    if not title:
        return None
    lat = re.search(r"myLatitude_arr\[0\] = '([\d.]*)'", page)
    lng = re.search(r"myLongitude_arr\[0\] = '([\d.]*)'", page)
    return {
        "title": text(title.group(1)),
        "summary": between(page, '<div class="main-content-box main-content-content', '<div class="adjustment-text'),
        "information": between(page, '<div class="information-content-box interval-main', "<!-- RWD版 -->"),
        "furniture": between(page, '<ul class="furniture-grid">', "</ul>"),
        "features": between(page, '<ul class="features-description', "</div>"),
        "environment": between(page, '<div class="environment-title', "</div>"),
        "transit": between(page, '<table class="surroundings ', "</table>"),
        "photos": between(page, '<div class="photo-box">', "<!-- 租屋警語 -->"),
        "lat": lat.group(1) if lat else None,
        "lng": lng.group(1) if lng else None,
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
        response = http.get(DETAIL_URL.format(listing_id))
        detail = None
        if response.status_code != 404:
            response.raise_for_status()
            detail = detail_fragments(response.text)
        if detail is None:
            log(f"{SOURCE}: {listing_id} has no detail page (removed?); skipped for {UnavailableListings.RETRY_DAYS} days")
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


# --- normalize -----------------------------------------------------------------

def labelled(fragment: str | None) -> dict[str, str]:
    """'<span>標籤：</span><p>值</p>' rows and '標籤：值' lines -> {標籤: 值}; '--' (not stated) is dropped."""
    values: dict[str, str] = {}
    for label, value in re.findall(r"<li[^>]*>\s*<span[^>]*>(.*?)</span>(.*?)</li>", fragment or "", flags=re.S):
        key = text(label).rstrip("：:").strip()
        if "Conditional-content" in value:  # 有/無 checkboxes: the checked one is the answer
            checked = re.search(r"checked>\s*<label[^>]*>\s*([^<\s]+)", value)
            values[key] = checked.group(1) if checked else ""
            continue
        value = re.sub(r'<span class="ping-readme-btn">.*', "", value, flags=re.S)  # 坪數說明 popup
        value = re.sub(r'<div id="feeWarningText".*', "", value, flags=re.S)  # 管理費 disclaimer
        values[key] = text(value)
    for line in re.findall(r'<li class="text-Adjustment">(.*?)</li>', fragment or "", flags=re.S):
        key, _, value = text(line).partition("：")
        values.setdefault(key.strip(), value.strip())
    return {k: v for k, v in values.items() if k and v and not re.fullmatch(r"--\S?", v)}


def yes_no(value: str | None) -> bool | None:
    return YES_NO.get((value or "").strip())


def area_breakdown(fragment: str | None) -> dict[str, float]:
    parts = {"主建物": "mainBuildingPing", "附屬建物": "accessoryBuildingPing", "共有部份": "commonAreaPing"}
    breakdown = {}
    for label, key in parts.items():
        match = re.search(rf"{label}\s*([\d.]+)\s*坪", fragment or "")
        if match:
            breakdown[key] = float(match.group(1))
    if "mainBuildingPing" in breakdown:
        breakdown["indoorPing"] = round(breakdown["mainBuildingPing"] + breakdown.get("accessoryBuildingPing", 0), 2)
    return breakdown


def building_type(shape: str | None) -> str | None:
    """'大樓(11層含以上有電梯)', '華廈(10層含以下有電梯)', '公寓(5樓含以下無電梯)'."""
    return next((kind for word, kind in BUILDING_TYPES.items() if (shape or "").startswith(word)), None)


def elevator(shape: str | None) -> bool | None:
    if "無電梯" in (shape or ""):
        return False
    if "有電梯" in (shape or ""):
        return True
    return None


def floor_text(value: str | None) -> str | None:
    """'1樓/共5樓' -> '1F/5F', 'B1樓/共12樓' -> 'B1/12F' (the format parse_floor reads)."""
    if not value:
        return None
    current, _, total = value.partition("/")
    current = current.replace("樓", "").strip()
    total = total.replace("共", "").replace("樓", "").strip()
    if not (current.upper().startswith("B") or "頂" in current or "加蓋" in current):
        current += "F"
    return f"{current}/{total}F" if total else current


def management_fee(value: str | None, included_text: str) -> tuple[int | None, bool | None]:
    """管理費 row '約$1,872元(不含租金內)' / '約$1,500元(已含租金內)' / '--', plus the '含：管理費…' line."""
    if "管理費" in included_text or "已含租金" in (value or ""):
        return 0, True
    amount = number((value or "").replace("$", ""))
    if amount is None or amount == 0:
        return None, None  # '--', or '$0 not included' (left at the form default): ask
    return int(amount), False


def parse_layout(text_: str | None) -> dict:
    """'2房2廳1.5衛(含加蓋 1房)': counts include the 加蓋 part; Sinyi omits zero rooms or living rooms."""
    main = re.split(r"\(", text_ or "")[0]

    def count(unit: str):
        match = re.search(rf"(\d+(?:\.\d+)?){unit}", main)
        if not match:
            return 0 if unit in ("房", "廳") and re.search(r"\d(房|廳|衛)", main) else None
        value = float(match.group(1))
        return int(value) if value.is_integer() else value

    return {"rooms": count("房"), "livingRooms": count("廳"), "bathrooms": count("衛"), "balconies": None}


def taipei_iso(value: str | None) -> str | None:
    """'2026/11/06 09:01' (Taipei time) -> '2026-11-06T09:01:00+08:00'."""
    match = re.fullmatch(r"(\d{4})/(\d{2})/(\d{2}) (\d{2}):(\d{2})", (value or "").strip())
    return "{}-{}-{}T{}:{}:00+08:00".format(*match.groups()) if match else value


def unit_kind(uses: list[str]) -> str | None:
    """整層住家 wins when a listing is filed under both uses (both kinds pass the criteria)."""
    return next((USES[use] for use in USES if use in uses), None)


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw["detail"]
    listing_id = item["id"]
    info = labelled(detail.get("information"))
    summary = labelled(detail.get("summary"))
    summary_text = text(detail.get("summary"))
    included = re.search(r"含：(.*)", summary_text)
    included_text = included.group(1).strip() if included and included.group(1).strip() != "--" else ""
    notes: list[str] = []

    address = info.get("地址") or summary.get("地址") or item.get("address")
    district = district_in(address, city())
    lat, lng = number(detail.get("lat")), number(detail.get("lng"))

    price_match = re.search(r'class="price-r">\s*([\d,]+)', detail.get("summary") or "")
    rent = int(price_match.group(1).replace(",", "")) if price_match else item.get("price")
    fee, fee_included = management_fee(info.get("管理費"), included_text)
    parking = info.get("車位")

    floor_raw = info.get("樓層") or summary.get("樓層")
    floor = parse_floor(floor_text(floor_raw))
    rooftop = info.get("頂樓加蓋") or ""
    if "含頂樓加蓋" in rooftop and "不含" not in rooftop:
        floor["isRooftopAddition"] = None  # the flat includes a rooftop addition: ask how much of it
        notes.append(note("rooftop-includes-addition", words=rooftop))
    layout_text = summary.get("格局") or info.get("格局") or item.get("layout") or ""
    added_layout = info.get("加蓋格局") or ""
    has_added_rooms = bool(added_layout) or "加蓋" in layout_text
    if has_added_rooms:
        added = note("layout-added-rooms-detail", added=added_layout) if added_layout and "加蓋" not in layout_text else ""
        notes.append(note("layout-added-rooms", layout=layout_text, added=added))
    layout = parse_layout(layout_text)
    shape = info.get("型態")
    registered = number(info.get("權狀坪數"))
    rented = number(info.get("出租坪數"))
    breakdown = area_breakdown(detail.get("information"))
    if rented is not None:
        breakdown["rentedPing"] = rented
    kind = unit_kind(item.get("uses") or [])
    area, area_kind = registered or item.get("areaPing"), "registered"
    if rented and registered and rented < PARTIAL_RENTAL_RATIO * registered:
        # only part of the registered unit is let (a suite cut out of a larger flat): ask
        area, area_kind, kind = rented, "listed-usable", None
        notes.append(note("partial-rental", rented=rented, registered=registered))
    furniture = [text(name) for checked, name in re.findall(
        r'class="hook-red"[^>]*?(checked)?\s*>.*?<span class="label-chars">(.*?)</span>',
        detail.get("furniture") or "", flags=re.S) if checked]
    features = [text(li) for li in re.findall(r"<li>(.*?)<li>", detail.get("features") or "", flags=re.S) if text(li)]
    surroundings = re.findall(r"<span>([^<]+)</span>", detail.get("environment") or "")
    stations = re.findall(r'<div class="mrt-info-station">([^<]*)', detail.get("transit") or "")
    photos = re.findall(r'<img src="(https://res\.sinyi\.com\.tw/rent/[^"]+/bigimg/[^"]+)"', detail.get("photos") or "")
    broker = re.search(r'class="contact-broker redred">.*?<span>[^<]*</span><span>([^<]*)</span>.*?<h2>\s*([^<]*?)\s*</h2>',
                       detail.get("summary") or "", flags=re.S)
    store = re.search(r"【([^】]*)】", summary_text)
    updated = re.search(r"更新日期：\s*([\d/]+ [\d:]+)", summary_text)
    description = "\n".join(([f"租金含：{included_text}"] if included_text else []) + features)

    return {
        "id": f"{SOURCE}-{listing_id}",
        "source": SOURCE,
        "sourceListingId": listing_id,
        "url": DETAIL_URL.format(listing_id),
        "title": detail.get("title") or item.get("title"),
        "rawPath": str((raw_dir(SOURCE) / f"{listing_id}.json").relative_to(INSTANCE_DIR)),
        "listingStatus": "active",
        "address": address,
        "district": district,
        "location": {"lat": lat, "lng": lng} if lat and lng else None,
        "locationPrecision": ("exact" if re.search(r"\d+號", address or "") else "street") if lat and lng else None,
        "locationSource": "sinyi-position" if lat and lng else None,
        "rentTwd": rent,
        "managementFeeTwd": fee,
        "managementFeeIncluded": fee_included,
        "parkingFeeTwd": None,  # never stated separately
        "totalMonthlyTwd": rent + fee if rent and fee is not None else None,
        "depositMonths": deposit_months(summary.get("押金")),
        # the pipeline overrules shared flats posted as whole units
        "unitKind": kind,
        "buildingType": building_type(shape),
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        **layout,
        "areaPing": area,
        "areaKind": area_kind,
        "areaBreakdown": breakdown,
        "hasElevator": elevator(shape),
        "hasBalcony": None,  # not a field on Sinyi; Jev reads the feature text
        "hasKitchen": None,  # Jev reads it from the text; 開伙：可 is the fallback
        "cookingAllowed": yes_no(info.get("開伙")),
        "furniture": furniture,
        "appliances": [],
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        **({"isIllegalPartition": None} if has_added_rooms else {}),  # an added (加蓋) room may be a partition: ask
        "legalUse": info.get("法定用途"),
        "buildingAgeYears": number(info.get("屋齡")),
        "facing": info.get("大樓朝向"),
        "nearestTransit": {"name": stations[0], "meters": None} if stations else None,  # site order, not distance
        "petsAllowed": yes_no(info.get("寵物")),
        "taxDeductible": None,
        "householdRegistrationAllowed": None,
        "parking": parking,
        "minimumLease": info.get("租期"),
        "decoration": None,
        "sourceTags": list(dict.fromkeys((item.get("tags") or []) + surroundings
                                         + ([f"警衛管理：{info['警衛管理']}"] if info.get("警衛管理") else []))),
        "posterKind": "agent",
        "postedAt": None,
        "updatedAt": taipei_iso(updated.group(1) if updated else item.get("updatedAt")),
        "contact": {
            "name": (broker.group(1).strip() or None) if broker else None,
            "company": store.group(1).strip() if store else NAME,
            "phone": (broker.group(2).strip() or None) if broker else None,
            "line": None,
        },
        "description": description or None,
        "reviewNotes": notes,
        "jevInputs": {"layout": layout_text, "floor": floor_raw or ""},
        "photoUrls": photos,
    }
