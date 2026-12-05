"""21世紀不動產 (century21.com.tw/rent): server-rendered HTML list and detail pages, 1 request per second.

The list is searched by district zip codes, 電梯大樓 + 電梯華廈 (walk-ups and
townhouses cannot pass the elevator requirement) and the price ceiling; cards
whose 現況 is not housing (店面, 市場, 辦公 …) or whose title says 雅房 are
dropped before any detail fetch. Detail pages give 法定用途, 管理費 and the
registered (謄本) area breakdown but no coordinates, deposit, cooking, pets or
dates; the address stops at the road section, so the pipeline geocodes it.
robots.txt is an empty `Disallow:` (everything allowed).

Every listing is posted by a franchise agent. Raw files keep only the detail
fragments we parse plus the agent card as fields (never whole pages). Detail
pages that 404 are remembered in data/cache/century21-unavailable.json and
skipped for 7 days or until their list entry changes.
"""

from __future__ import annotations

import re
import sys
import time

from ..common import INSTANCE_DIR, PoliteClient, city, list_snapshot, log, max_monthly_total, now_iso, raw_dir, read_json, search_districts, write_json
from ..listing_rules import number, parse_floor
from ..messages import note
from .source_helpers import UnavailableListings, district_in, html_text as text, load_site_table

SOURCE = "century21"
NAME = "21世紀不動產"
SITE = "https://www.century21.com.tw"
LIST_URL = SITE + "/rent/{city}/{zips}/{kinds}?priceFilter=0-{max_total}"
DETAIL_URL = SITE + "/rentpage/{}"
# city slug and district codes from the site's own search form: postal codes, except that the
# districts of 新竹市 and 嘉義市 (which share one postal code) get codes of their own
CITIES = load_site_table(__file__, "century21_regions.json")
SUPPORTED_CITIES = frozenset(CITIES)
LIVE_VERIFIED_CITIES = frozenset({"臺北市", "新北市"})
# hugh-rise 電梯大樓, mid-rise 電梯華廈 (the site's spelling); condo 公寓 and townhouse_villa have no elevator
BUILDING_KINDS = "hugh-rise_mid-rise"
MAX_PAGES = 10  # 20 cards a page; the search returns a handful
BUILDING_TYPES = {"電梯大樓": "elevator-building", "電梯華廈": "mid-rise-with-elevator", "華廈": "mid-rise-with-elevator",
                  "大樓": "elevator-building", "公寓": "walk-up-apartment", "透天": "townhouse", "別墅": "townhouse"}
# 現況 in the card's "電梯華廈 [住宅]"; anything without 住 or 套房 (店面, 市場, 辦公, 廠辦 …) is not a home
HOUSING_STATUS = re.compile(r"住|套房")
ROOM_TITLE = re.compile(r"雅房")
# rooms cut out of one flat, e.g. "套房B室", or an explicit shared rental
SHARED_TITLE = re.compile(r"[A-Za-z]室|分租|共生|共居")
TRANSIT_LINE = re.compile(r"捷運\s*-\s*([^\n]+)")


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer=SITE + "/rent")


def search_url() -> str:
    max_total = max_monthly_total()
    site_city = CITIES[city()]
    zips = "_".join(sorted({site_city["zips"][d] for d in search_districts()}))
    return LIST_URL.format(city=site_city["slug"], zips=zips, kinds=BUILDING_KINDS, max_total=max_total)


def between(page: str, start: str, end: str) -> str | None:
    """The fragment from `start` up to (not including) the next `end`, or None."""
    i = page.find(start)
    if i < 0:
        return None
    j = page.find(end, i + len(start))
    return page[i:j] if j >= 0 else None


def money(value: str | None) -> int | None:
    found = number(value)
    return int(found) if found is not None else None


def parse_card(card: str) -> dict:
    """One list card: id, title, price (after any cut), address, '類型 [現況]', layout, area, floor, age."""
    def first(pattern: str) -> str | None:
        match = re.search(pattern, card, flags=re.S)
        return text(match.group(1)) if match else None

    spans = [text(s) for s in re.findall(r"<span[^>]*>(.*?)</span>",
                                         between(card, 'fa-home"></i></div>', "</div>") or "", flags=re.S)]
    kind = next((s for s in spans if "[" in s), None)
    status = re.search(r"\[(.*?)\]", kind or "")
    return {
        "id": first(r'href="[^"]*/rentpage/(\d+)"'),
        "title": first(r'class="list_info_name">\s*<a[^>]*>(.*?)</a>'),
        "community": first(r'class="community">(.*?)</div>'),
        "price": money(first(r'class="new-price">([\d,]+)')),
        "originalPrice": money(first(r'class="original-price">([\d,]+)')),
        "address": first(r'fa-map-marker-alt"></i></div>\s*<span>(.*?)</span>'),
        "kind": kind,
        "status": status.group(1).strip() if status else None,
        "layout": next((s for s in spans if re.search(r"\d(房|廳|衛)", s)), None),
        "areaPing": number(next((s for s in spans if s.endswith("坪")), None)),
        "floor": next((s for s in spans if re.search(r"樓\s*/", s)), None),
        "buildingAgeYears": number(next((s for s in spans if s.endswith("年")), None)),
    }


def plausible(item: dict, max_total: int) -> bool:
    """Housing (not a shop or market), not a single room, priced within budget."""
    return (
        bool(item.get("id"))
        and (item.get("status") is None or bool(HOUSING_STATUS.search(item["status"])))
        and not ROOM_TITLE.search(item.get("title") or "")
        and item.get("price") is not None and 0 < item["price"] <= max_total
    )


def fetch_list() -> dict[str, dict]:
    http = client()
    url = search_url()
    max_total = max_monthly_total()
    found: dict[str, dict] = {}
    total = 0
    for page_number in range(1, MAX_PAGES + 1):
        response = http.get(url + ("" if page_number == 1 else f"&page={page_number}"))
        response.raise_for_status()
        page = response.text
        count = re.search(r'class="product-count">\s*顯示\s*([\d,]+)\s*項', page)
        total = int(count.group(1).replace(",", "")) if count else 0
        new = 0
        listing = between(page, 'id="product_list"', 'id="pagination"') or ""
        for card in re.split(r'<div class="item">', listing)[1:]:
            item = parse_card(card)
            if item["id"] and item["id"] not in found:
                found[item["id"]] = item
                new += 1
        log(f"{SOURCE}: list page {page_number}, {len(found)} of {total}")
        if not count and "product_list" not in page:
            log(f"{SOURCE}: WARNING page {page_number} has no result list; the layout may have changed")
        if not new or len(found) >= total:
            break
    else:
        log(f"{SOURCE}: WARNING stopped at {MAX_PAGES} pages with {len(found)} of {total}; raise MAX_PAGES")
    items = {listing_id: item for listing_id, item in found.items() if plausible(item, max_total)}
    log(f"{SOURCE}: {len(found)} listed, {len(items)} housing within budget")
    write_json(list_snapshot(SOURCE), {"fetchedAt": now_iso(), "search": url, "total": total,
                                       "dropped": {i: {"title": it["title"], "kind": it["kind"], "price": it["price"]}
                                                   for i, it in found.items() if i not in items},
                                       "items": items})
    return items


def agent_card(page: str) -> dict:
    """The first 經紀人員 card: name, franchise store, mobile and licence (stays in local raws only)."""
    card = between(page, '<div class="agent">', "<hr>") or ""

    def h5(kind: str) -> str | None:
        match = re.search(rf'<h5 class="{kind}">(.*?)</h5>', card, flags=re.S)
        return text(match.group(1)) or None if match else None

    certificate = h5("certificate")
    return {"name": h5("name"), "store": h5("address"), "phone": h5("tel"),
            "certificate": certificate.replace("營業員證號", "").strip() if certificate else None}


def detail_fragments(page: str) -> dict | None:
    """Keep only the parts of a detail page we parse; None when the listing is gone."""
    header = between(page, '<div class="object_header', '<p class="socialsharing')
    if not header or 'class="object_title"' not in header:
        return None
    return {
        # title, address, price (with the pre-cut price), area / layout / type / floor chips
        "header": header,
        "photos": between(page, '<div class="fotorama"', "</div>"),
        "agent": agent_card(page),
        # franchise company, office address and phone
        "store": between(page, '<div class="store">', "</ul>"),
        # 物件詳情 text, 物件資料 rows, 謄本 table and area rows, 生活機能
        "object": between(page, '<div class="object">', '<div class="map_div"'),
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
        if (
            raw is None
            or raw.get("fetchedAtEpoch", 0) < stale_before
            or raw.get("listItem", {}).get("price") != item.get("price")
        ):
            todo.append(listing_id)
        elif raw.get("listItem") != item:
            # list data changed but the detail is fresh: update locally, no request
            write_json(path, {**raw, "listItem": item})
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

def rows(fragment: str | None) -> dict[str, str]:
    """'<h6 class="col-5"><span>標籤</span></h6><div class="col-7 val">值</div>' -> {標籤: 值}."""
    pairs = re.findall(r'<h6 class="col-5"><span>(.*?)</span></h6>\s*<div class="col-7 val">(.*?)</div>',
                       fragment or "", flags=re.S)
    return {text(k): text(v) for k, v in pairs if text(k) and text(v)}


def transcript(fragment: str | None) -> dict[str, list[tuple[str, float]]]:
    """謄本 table: {附屬建物: [(陽台, 1.29), (花台, 0.23)], 主建物: [...], 公設: [...]}."""
    table = between(fragment or "", '<table class="transcript"', "</table>") or ""
    groups: dict[str, list[tuple[str, float]]] = {}
    current = None
    for header, label, value in re.findall(r"<th[^>]*>(.*?)</th>|<td>(.*?)</td>\s*<td>(.*?)</td>", table, flags=re.S):
        if header:
            current = groups.setdefault(text(header), [])
        elif current is not None and number(value) is not None:
            current.append((text(label), number(value)))
    return groups


def area_breakdown(info: dict[str, str]) -> dict[str, float]:
    parts = {"主建物面積": "mainBuildingPing", "附屬建物面積": "accessoryBuildingPing", "共同使用部分面積": "commonAreaPing"}
    breakdown = {key: number(info[label]) for label, key in parts.items() if number(info.get(label)) is not None}
    if "mainBuildingPing" in breakdown:
        breakdown["indoorPing"] = round(breakdown["mainBuildingPing"] + breakdown.get("accessoryBuildingPing", 0), 2)
    return breakdown


def balcony(groups: dict[str, list[tuple[str, float]]]) -> bool | None:
    """A registered 陽台 means yes; anything else (no table, only 雨遮 / 花台) is not stated."""
    accessory = groups.get("附屬建物") or []
    return True if any("陽台" in label or "露台" in label for label, size in accessory if size > 0) else None


def floor_text(value: str | None) -> str | None:
    """'4 樓 / 10 樓' -> '4F/10F', 'B1 樓 / 12 樓' -> 'B1/12F', '1--1 樓 / 7 樓' -> '1F/7F'."""
    if not value:
        return None
    current, _, total = value.partition("/")
    current = current.replace("樓", "").strip()
    span = re.fullmatch(r"(B?\d+)\s*-+\s*(B?\d+)", current, flags=re.I)
    if span:  # a span of floors, e.g. 1--1 (one floor) or 1--2 (two floors): keep the lowest
        current = span.group(1)
    total = total.replace("樓", "").strip()
    if re.fullmatch(r"\d+", current):
        current += "F"
    return f"{current}/{total}F" if total else current


def building_type(kind: str | None) -> str | None:
    """'電梯華廈 [住宅]', '電梯大樓 [店面]', '公寓(無電梯) [市場]'."""
    return next((value for word, value in BUILDING_TYPES.items() if (kind or "").startswith(word)), None)


def elevator(kind: str | None) -> bool | None:
    kind = (kind or "").split("[")[0]
    if "無電梯" in kind or kind.startswith("公寓"):
        return False
    if "電梯" in kind:
        return True
    return None


def layout_counts(value: str | None) -> dict:
    """'1房(室)1衛', '3房(室)2廳2衛', '1廳1衛': the site leaves out zero rooms or living rooms."""
    def count(unit: str):
        match = re.search(rf"(\d+(?:\.\d+)?)(?:{unit})", value or "")
        if not match:
            return 0 if unit != "衛" and re.search(r"\d(房|廳|衛)", value or "") else None
        found = float(match.group(1))
        return int(found) if found.is_integer() else found

    return {"rooms": count("房"), "livingRooms": count("廳"), "bathrooms": count("衛"), "balconies": None}


def unit_kind(title: str, layout: dict) -> str | None:
    """The site has no 整層 / 套房 field; the whole registered unit is let unless the title says otherwise.

    The layout decides before a 套房 in the title: '大安三房含套房' (3房2廳) is a whole flat
    with an en-suite bedroom. The title only names a suite for at most 1 room and no 廳.
    """
    if ROOM_TITLE.search(title):
        return "room"
    if SHARED_TITLE.search(title):
        return None  # a room cut out of a flat: ask
    rooms, living = layout["rooms"], layout["livingRooms"]
    if (rooms or 0) >= 2 or (living or 0) >= 1:
        return "whole-unit"
    if rooms == 1 or (rooms == 0 and living == 0 and "套房" in title):
        return "independent-suite"
    return None  # no layout on the page: a 套房 title alone does not tell a suite from a flat


def management_fee(value: str | None) -> tuple[int | None, bool | None]:
    """'1,100 元 / 月繳'; a missing row or '0' is not stated."""
    if not value:
        return None, None
    if "含" in value and "不含" not in value:
        return 0, True
    amount = money(value)
    if not amount:
        return None, None
    return amount, False


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw["detail"]
    listing_id = str(item["id"])
    header, info_html = detail.get("header") or "", detail.get("object") or ""
    info = rows(info_html)
    groups = transcript(info_html)
    notes: list[str] = []

    title_match = re.search(r'<h1 class="object_title">(.*?)</h1>', header, flags=re.S)
    title = text(title_match.group(1)) if title_match else item.get("title") or ""
    address_match = re.search(r"<p><span>地址</span>(.*?)</p>", header, flags=re.S)
    address = info.get("地址") or (text(address_match.group(1)) if address_match else None) or item.get("address")
    district = district_in(address, city())

    price = re.search(r'<samp class="price">\s*([\d,]+)', header)
    rent = money(price.group(1)) if price else (money(info.get("租金")) or item.get("price"))
    original = re.search(r'<samp class="order-price">\s*([\d,]+)', header)
    if original and money(original.group(1)) != rent:
        notes.append(note("price-cut", original=money(original.group(1)), rent=rent))
    fee, fee_included = management_fee(info.get("管理費"))

    kind = info.get("類型/現況") or item.get("kind")
    status = re.search(r"\[(.*?)\]", kind or "")
    floor_raw = info.get("樓層") or item.get("floor")
    floor = parse_floor(floor_text(floor_raw))
    if floor["floor"] is not None and floor["totalFloors"] and floor["floor"] > floor["totalFloors"]:
        # e.g. '5 樓 / 4 樓': above the top registered floor is a rooftop addition
        floor["isRooftopAddition"] = True
        notes.append(note("floor-above-top", floor=floor_raw))
    layout_raw = info.get("格局") or item.get("layout") or ""
    layout = layout_counts(layout_raw)

    breakdown = area_breakdown(info)
    registered = number(info.get("建物登記面積"))
    area = number(info.get("坪數")) or registered or item.get("areaPing")

    description = text(re.search(r'<div class="full">(.*?)</div>', info_html, flags=re.S).group(1)) \
        if '<div class="full">' in info_html else ""
    transit = TRANSIT_LINE.search(info.get("交通狀況") or "")
    photos = re.findall(r'<img src="(https://www\.century21\.com\.tw/uploads/[^"]+)"', detail.get("photos") or "")
    store_lines = [text(li) for li in re.findall(r"<li>(.*?)</li>", detail.get("store") or "", flags=re.S)]
    store_phone = next((line.replace("電話", "").strip() for line in store_lines if line.startswith("電話")), None)
    agent = detail.get("agent") or {}
    parking = info.get("車位")
    surroundings = [f"{label}：{info[label]}" for label in ("鄰近學校", "鄰近市場", "鄰近公園") if info.get(label)]
    if status and not HOUSING_STATUS.search(status.group(1)):
        notes.append(note("use-site-status", status=status.group(1)))

    return {
        "id": f"{SOURCE}-{listing_id}",
        "source": SOURCE,
        "sourceListingId": listing_id,
        "url": DETAIL_URL.format(listing_id),
        "title": title,
        "rawPath": str((raw_dir(SOURCE) / f"{listing_id}.json").relative_to(INSTANCE_DIR)),
        "listingStatus": "active",
        "address": address,
        "district": district,
        # no coordinates on the site: the pipeline geocodes the (road-section) address
        "location": None,
        "locationPrecision": None,
        "locationSource": None,
        "rentTwd": rent,
        "managementFeeTwd": fee,
        "managementFeeIncluded": fee_included,
        "parkingFeeTwd": None,  # only ever in the description text
        "totalMonthlyTwd": rent + fee if rent and fee is not None else None,
        "depositMonths": None,  # never stated
        "unitKind": unit_kind(title, layout),
        "buildingType": building_type(kind),
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        **layout,
        "areaPing": area,
        # 坪數 is the 建物登記面積 (權狀), common areas included
        "areaKind": "registered",
        "areaBreakdown": breakdown or None,
        "hasElevator": elevator(kind),
        "hasBalcony": balcony(groups),
        "hasKitchen": None,
        "cookingAllowed": None,
        "furniture": [],
        "appliances": [],
        # 現況 [店面] says it is let as a shop; listing_rules keeps a stated True
        "isStorefront": True if status and "店面" in status.group(1) else None,
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        "legalUse": info.get("法定用途"),
        "buildingAgeYears": number(info.get("屋齡")) if info.get("屋齡") else item.get("buildingAgeYears"),
        "facing": info.get("朝向"),
        "nearestTransit": {"name": transit.group(1).strip(), "meters": None} if transit else None,
        "petsAllowed": None,
        "taxDeductible": None,
        "householdRegistrationAllowed": None,
        "parking": {"無": "無車位", "有": "有車位"}.get(parking or "", parking),
        "minimumLease": None,
        "decoration": None,
        "sourceTags": ([kind] if kind else []) + ([f"警衛管理：{info['警衛管理']}"] if info.get("警衛管理") else [])
                      + surroundings,
        "posterKind": "agent",
        "postedAt": None,
        "updatedAt": None,
        "contact": {
            "name": agent.get("name"),
            "company": f"{NAME} {agent['store']}" if agent.get("store") else NAME,
            "phone": agent.get("phone") or store_phone,
            "line": None,
        },
        "description": description or None,
        "reviewNotes": notes,
        "jevInputs": {"layout": layout_raw, "floor": floor_raw or ""},
        "photoUrls": photos,
    }
