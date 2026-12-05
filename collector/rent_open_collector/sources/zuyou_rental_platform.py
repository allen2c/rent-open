"""租寓 Zuyou (zuyou.com.tw): a rent-management company's own site, Rails server-rendered HTML.

One search request returns every 整層住家 listing in Taiwan at once (no paging).
The page also embeds `gon.datas`, a map of full street address (with house
number) -> listings with latitude/longitude and slug, so the city/district
filter and the coordinates come from the list page; the search form's city and
district parameters are ignored by the site. Only listings in the searched
districts of the configured city whose card rent fits the budget get a detail fetch.

Detail pages (/houses/<slug>) state rent, deposit, management fee, floor,
area, room/bathroom/balcony counts, the vacancy date, minimum lease and
checklists (特色, 設施, 公共設施, 傢俱, 住客規定). A checklist item that is
absent is not a "no", so absent items stay null.

robots.txt only lists the sitemap (nothing disallowed). Detail pages that are
gone are remembered in data/cache/zuyou-rental-platform-unavailable.json and
skipped for 7 days or until their list entry changes.
"""

from __future__ import annotations

import html
import json
import re
import sys
import time
from datetime import date, datetime

from .. import taiwan_regions
from ..common import INSTANCE_DIR, PoliteClient, city, list_snapshot, log, max_monthly_total, now_iso, raw_dir, read_json, search_districts, write_json
from ..listing_rules import number, parse_floor, parse_layout
from ..messages import note
from .source_helpers import ALL_CITIES, UnavailableListings, html_text as text

SOURCE = "zuyou-rental-platform"
NAME = "租寓"
SITE = "https://www.zuyou.com.tw"
# q[rooms_room_type_eq]: 3 整層住家, 1 套房, 2 雅房, 99 any. Type 1 mostly returns shared flats split into
# rooms (and every whole unit again), so only whole units are searched.
LIST_URL = f"{SITE}/search?q[rooms_count_gteq]=1&q[rooms_room_type_eq]=3"
DETAIL_URL = SITE + "/houses/{}"
# one request returns all of Taiwan and the city is read from each address, so any city works
SUPPORTED_CITIES = ALL_CITIES
LIVE_VERIFIED_CITIES = frozenset({"臺北市", "新北市"})
COMPANY = "租寓平台股份有限公司"
# house-type label in the detail header -> unitKind; 套雅房 is a flat let room by room, and its
# rent table then names each room's type (套房 = shared-flat suite, 雅房 = room)
UNIT_KINDS = {"整層住家": "whole-unit", "獨立套房": "independent-suite", "分租套房": "shared-suite", "雅房": "room"}
SHARED_FLAT = "套雅房"
ROOM_TYPES = {"套房": "shared-suite", "雅房": "room"}
ROOFTOP_KEYWORDS = re.compile(r"頂樓加蓋|頂加")
LAYOUT_DIGITS = {"一": "1", "二": "2", "兩": "2", "三": "3", "四": "4", "五": "5"}
# '1房1廳1衛' or '一房一廳' in the title or description
LAYOUT_TEXT = re.compile(r"([1-9一二兩三四五])\s*房\s*([0-9一二兩三四五])\s*廳(?:\s*([1-9一二兩三四五])\s*衛)?")
# '攜帶寵物入住者，每月租金另加 NT$1,500'
PET_SURCHARGE = re.compile(r"寵物[^。\n]{0,40}?(?:另加|加收|另收|加價|多收)[^。\n\d]{0,12}([\d,]+)?")


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer=f"{SITE}/")


# --- list ------------------------------------------------------------------------

def parse_rent(price_text: str) -> tuple[int | None, int | None]:
    """'NT$36000 / 月' -> (36000, 36000); 'NT$14000~17500 / 月' (rooms let separately) -> (14000, 17500)."""
    values = [int(v) for v in re.findall(r"\d+", (price_text or "").replace(",", ""))]
    return (min(values), max(values)) if values else (None, None)


def parse_cards(page: str) -> dict[str, dict]:
    """Search result cards by slug, joined with the embedded gon.datas address/coordinates."""
    positions: dict[str, dict] = {}
    match = re.search(r"gon\.datas=(\{.*?\});\s*\n", page)
    for address, houses in (json.loads(match.group(1)) if match else {}).items():
        for house in houses:
            positions[house["slug"]] = {"address": address, **house}
    items = {}
    for card in re.split(r'(?=<div class="house-card map-js-house-item")', page)[1:]:
        head = re.match(r'<div class="house-card map-js-house-item" id="([^"]+)" data-house-id="([^"]+)" data-house-name="([^"]*)"', card)
        if not head:
            continue
        slug, house_id, name = head.groups()
        facts = [text(f) for f in re.findall(r'<div class="house-basic__icon-text[^"]*">(.*?)</div>', card, flags=re.S)]
        price = next((f for f in facts if f.startswith("NT$")), "")
        rent_min, rent_max = parse_rent(price)
        position = positions.get(slug) or {}
        items[slug] = {
            "slug": slug,
            "houseId": house_id,
            "title": html.unescape(name),
            "floor": next((f for f in facts if re.fullmatch(r"\S*F\s*/\s*\S*F", f)), None),
            "area": next((f for f in facts if f.endswith("坪")), None),
            "rooms": next((f for f in facts if f.endswith("房間")), None),
            "bathrooms": next((f for f in facts if f.endswith("衛浴")), None),
            "price": price or None,
            "rentMin": rent_min,
            "rentMax": rent_max,
            "address": position.get("address"),
            "latitude": position.get("latitude"),
            "longitude": position.get("longitude"),
        }
    return items


def district_of(address: str | None) -> str | None:
    """'台北市松山區南京東路…' -> '松山區' when the address starts with the searched city."""
    found_city, district, _ = taiwan_regions.split_address(address)
    return district if found_city == city() else None


def plausible(item: dict, districts: set[str], max_total: int) -> bool:
    """A searched district and a card rent within budget (the lowest rent when it is a range)."""
    return district_of(item.get("address")) in districts and item.get("rentMin") is not None and item["rentMin"] <= max_total


def fetch_list() -> dict[str, dict]:
    response = client().get(LIST_URL)
    response.raise_for_status()
    every = parse_cards(response.text)
    count = re.search(r"為您找到\s*<strong[^>]*>(\d+)</strong>", response.text)
    total = int(count.group(1)) if count else None
    if total is not None and total != len(every):
        log(f"{SOURCE}: WARNING the page says {total} listings but {len(every)} cards were parsed")
    if every and not any(item["address"] for item in every.values()):
        log(f"{SOURCE}: WARNING no addresses found in gon.datas; the page layout may have changed")
    max_total = max_monthly_total()
    districts = set(search_districts())
    items = {slug: item for slug, item in every.items() if plausible(item, districts, max_total)}
    in_city = sum(1 for item in every.values() if taiwan_regions.split_address(item.get("address"))[0] == city())
    log(f"{SOURCE}: {len(every)} whole units in Taiwan, {in_city} in {city()}, {len(items)} in searched districts within budget")
    write_json(list_snapshot(SOURCE), {
        "fetchedAt": now_iso(),
        "search": {"url": LIST_URL, "districts": sorted(districts), "maxRentTwd": max_total},
        "total": len(every),
        "items": items,
    })
    return items


# --- details ---------------------------------------------------------------------

def between(page: str, start: str, end: str) -> str | None:
    i = page.find(start)
    if i < 0:
        return None
    j = page.find(end, i + len(start))
    return page[i:j] if j >= 0 else page[i:]


def detail_fragments(page: str) -> dict | None:
    """Keep only the parts of a detail page we parse; None when it is not a listing page."""
    header = between(page, '<div class="house-content__header">', "<!-- Information details -->")
    if not header or "house-title" not in header:
        return None
    # the 特色 badges (when a listing has any) sit between the header and the details
    header = header.split('<div class="houses partials features">')[0]
    title = re.search(r"<title>(.*?)</title>", page, flags=re.S)
    return {
        "pageTitle": text(title.group(1)) if title else None,
        # title, district, operator, phone, house type, floor, area, minimum lease, rent table
        "header": header,
        "features": between(page, '<div class="houses partials features">', "<!-- Information details -->"),
        # 規定及設施: rooms/bathrooms/balconies, fees, extra fees, equipment, rules
        "details": between(page, "<!-- Information details -->", "<!-- About Property -->"),
        "about": between(page, "<!-- About Property -->", '<div\n\t\t\tclass="house-map"')
        or between(page, "<!-- About Property -->", 'class="house-map"'),
        "photos": re.findall(r"<div id='img-\d+'\s+class=\"img-wrapper[^\"]*\"\s+data-img-id=\"\d+\"\s+"
                             r"data-description=\"([^\"]*)\"\s+style=\"background-image: url\('([^']+)'\)", page),
    }


def fetch_details(max_details: int, refresh_hours: float) -> int:
    """Fetch up to max_details stale/new details; returns how many are still pending."""
    snapshot = read_json(list_snapshot(SOURCE))
    if not snapshot:
        sys.exit("run `list` first")
    stale_before = time.time() - refresh_hours * 3600
    unavailable = UnavailableListings(SOURCE)
    todo = []
    for slug, item in snapshot["items"].items():
        if unavailable.skip(slug, item):
            continue
        path = raw_dir(SOURCE) / f"{slug}.json"
        raw = read_json(path)
        if (
            raw is None
            or raw.get("fetchedAtEpoch", 0) < stale_before
            or raw.get("listItem", {}).get("price") != item.get("price")
        ):
            todo.append(slug)
        elif raw.get("listItem") != item:
            # list data changed but the detail is fresh: update locally, no request
            write_json(path, {**raw, "listItem": item})
    log(f"{SOURCE}: details pending {len(todo)}, this run {min(len(todo), max_details)}")
    http = client()
    started = time.time()
    for done, slug in enumerate(todo[:max_details], 1):
        response = http.get(DETAIL_URL.format(slug))
        detail = None
        if response.status_code != 404:
            response.raise_for_status()
            detail = detail_fragments(response.text)
        if detail is None:
            log(f"{SOURCE}: {slug} has no detail page (removed?); skipped for {UnavailableListings.RETRY_DAYS} days")
            unavailable.mark(slug, snapshot["items"][slug])
            continue
        unavailable.clear(slug)
        write_json(raw_dir(SOURCE) / f"{slug}.json", {
            "fetchedAt": now_iso(),
            "fetchedAtEpoch": time.time(),
            "listItem": snapshot["items"][slug],
            "detail": detail,
        })
        if done % 25 == 0:
            eta = (time.time() - started) / done * (min(len(todo), max_details) - done)
            log(f"{SOURCE}: details {done}/{min(len(todo), max_details)}, ETA {eta / 60:.1f} min")
    return max(0, len(todo) - max_details)


# --- normalize -------------------------------------------------------------------

# the site mixes quote styles: blocks written by hand use class='…', partials use class="…",
# and an item's text sits in a <span> or (特殊樓層) a <div>
DETAIL_BLOCK = re.compile(r"""<div class=["']house-content__detail["']>""")
DETAIL_HEADER = re.compile(r"""<div class=["']house-content__detail-header["']>(.*?)</div>""", flags=re.S)
DETAIL_ITEM = re.compile(r"""<(span|div) class=["']house-content__details__text[^"']*["'][^>]*>(.*?)</\1>""", flags=re.S)


def checklist(details: str | None) -> dict[str, list[str]]:
    """規定及設施 groups: {'空間': ['1 房間', ...], '費用': [...], '設施': ['洗衣機', ...], '特殊樓層': ['頂樓加蓋']}."""
    groups = {}
    for block in DETAIL_BLOCK.split(details or "")[1:]:
        header = DETAIL_HEADER.search(block)
        if header:
            groups[text(header.group(1))] = [text(t) for _, t in DETAIL_ITEM.findall(block) if text(t)]
    return groups


def space_counts(groups: dict[str, list[str]]) -> dict[str, int]:
    """空間: '1 房間', '1 浴室', '0 陽台'."""
    counts = {}
    for entry in groups.get("空間", []):
        match = re.fullmatch(r"(\d+)\s*(\S+)", entry)
        if match:
            counts[match.group(2)] = int(match.group(1))
    return counts


def fees(groups: dict[str, list[str]]) -> dict[str, str]:
    """費用: '月租（NT）: 36000', '押金（月）: 2.0', '管理費（NT）: 4764'."""
    rows = {}
    for entry in groups.get("費用", []):
        key, colon, value = entry.replace("：", ":").partition(":")
        if colon:
            rows[re.sub(r"[（(].*?[）)]", "", key).strip()] = value.strip()
    return rows


def rent_table(header: str | None) -> dict[str, str]:
    """The 租屋資訊 table: 月租(新台幣) / 大小(m²) / 空房日期 (one row; more rows when rooms are let separately)."""
    heads = [text(h) for h in re.findall(r"<th>(.*?)</th>", header or "", flags=re.S)]
    rows = re.findall(r"<tr>(.*?)</tr>", (header or "").split("<tbody>", 1)[-1], flags=re.S)
    cells = [[text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)] for row in rows]
    cells = [row for row in cells if row]
    table = dict(zip(heads, cells[0])) if len(cells) == 1 else {}
    table["rowCount"] = str(len(cells))
    return table


def header_facts(header: str | None) -> list[str]:
    return [text(t) for t in re.findall(r"""<div class=["']house-basic__text["']>(.*?)</div>""", header or "", flags=re.S)]


def vacancy(value: str | None, fetched: date) -> tuple[str | None, bool | None]:
    """'2027/04/16 租約到期' -> ('2027-04-16', True when that is after the fetch day)."""
    match = re.search(r"(\d{4})/(\d{1,2})/(\d{1,2})", value or "")
    if not match:
        return None, None
    day = date(*map(int, match.groups()))
    return day.isoformat(), day > fetched


def management_fee(value: str | None) -> tuple[int | None, bool | None]:
    """'4764' -> (4764, False); a missing row or 0 is unknown (the form default), not 'included'."""
    amount = number(value)
    if not amount:
        return None, None
    return int(amount), False


def cooking_allowed(items: set[str]) -> bool | None:
    """'可開伙' or '可開伙(非明火)' -> True, '不可開伙' / '禁止開伙' -> False, not listed -> None."""
    if any(re.match(r"(?:不可|禁止)開伙", name) for name in items):
        return False
    return tri(any(name.startswith("可開伙") for name in items))


def tri(present: bool) -> bool | None:
    """Checklists only list what a place has: listed -> True, not listed -> unknown."""
    return True if present else None


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw.get("detail") or {}
    slug = item["slug"]
    header = detail.get("header") or ""
    groups = checklist(detail.get("details"))
    counts = space_counts(groups)
    fee_rows = fees(groups)
    table = rent_table(header)
    facts = header_facts(header)
    badges = [text(b) for b in re.findall(r'<span class="tw-like-badge">(.*?)</span>', detail.get("features") or "", flags=re.S)]
    every_item = set(badges) | {name for group, names in groups.items() if group not in ("空間", "費用") for name in names}
    notes: list[str] = []

    address = item.get("address")
    header_text = taiwan_regions.normalize(text(header))
    title_city = header_text.find(city())
    district = district_of(address) or (district_of(header_text[title_city:]) if title_city >= 0 else None)
    lat, lng = number(item.get("latitude")), number(item.get("longitude"))

    rent = number(fee_rows.get("月租")) or number(table.get("月租(新台幣)"))
    if rent is None and item.get("rentMin") == item.get("rentMax"):
        rent = item.get("rentMin")
    rent = int(rent) if rent else None
    fee, fee_included = management_fee(fee_rows.get("管理費"))
    if fee is None:
        notes.append(note("fee-not-stated"))

    kind_label = next((f for f in facts if f in UNIT_KINDS or f == SHARED_FLAT), None)
    kind = UNIT_KINDS.get(kind_label or "")
    if kind_label == SHARED_FLAT:
        kind = ROOM_TYPES.get(table.get("房間類型") or "")
    elif item.get("rentMin") != item.get("rentMax") or int(table.get("rowCount") or 1) > 1:
        # a rent range or several rent rows means rooms are let one by one
        kind = None
        notes.append(note("rent-range", price=item.get("price")))

    floor_raw = next((f for f in facts if re.fullmatch(r"\S*F\s*/\s*\S*F", f)), None) or item.get("floor") or ""
    floor_text = re.sub(r"\s+", "", floor_raw)
    floor = parse_floor(floor_text)
    above_top = bool(floor["floor"] and floor["totalFloors"] and floor["floor"] > floor["totalFloors"])
    if above_top:
        floor["totalFloors"] = None

    area = number(table.get("大小(m²)")) or number(next((f for f in facts if f.endswith("坪")), None)) or number(item.get("area"))
    balconies = counts.get("陽台")
    if balconies == 0:
        # the form shows 0 when nothing was entered, so 0 is not a reliable "no balcony"
        notes.append(note("balcony-zero"))

    lease = re.search(r"最短租期[:：]\s*([^<\n]+)", text(header))
    available, occupied = vacancy(table.get("空房日期"), datetime.fromisoformat(raw["fetchedAt"]).date()
                                  if raw.get("fetchedAt") else date.today())
    tags = list(dict.fromkeys(badges + groups.get("公共設施", []) + groups.get("住客規定", [])
                              + [f for f in facts if f != kind_label and not re.search(r"F\s*/|坪$", f)]))
    if occupied:
        tags.append("即將空出")
        notes.append(note("occupied-until", available=available))
    elif available:
        tags.append(f"空房日期 {available}")
    elif table.get("空房日期"):
        tags.append(table["空房日期"])  # e.g. 可立即入住

    about = detail.get("about") or ""
    paragraphs = [text(p) for p in re.findall(r'<p class="house__about-text">(.*?)</p>', about, flags=re.S)]
    # keep the Chinese paragraphs (each one is followed by an English translation) and drop licence lines
    description = "\n".join(p for p in paragraphs
                            if re.search(r"[一-鿿]", p) and not re.search(r"證照|登字第|經字第|股份有限公司", p))
    company = re.search(r'<div class="mt-md-2 mb-2 hidden-xs"[^>]*>(.*?)</div>', header, flags=re.S)
    phone = re.search(r'<a href="tel:[^"]*"[^>]*>(.*?)</a>', header, flags=re.S)
    photos = [url if url.startswith("http") else SITE + url for _, url in detail.get("photos") or []]
    rooftop_words = ROOFTOP_KEYWORDS.search(f"{item.get('title') or ''}\n{description}")
    special_floor = groups.get("特殊樓層", [])
    if any("加蓋" in name for name in special_floor):
        floor["isRooftopAddition"] = True
        floor["isBasement"] = False
        notes.append(note("special-floor-rooftop", floors="、".join(special_floor)))
    elif any("地下" in name for name in special_floor):
        floor["isBasement"] = True
        notes.append(note("special-floor-basement", floors="、".join(special_floor)))
    elif above_top and rooftop_words:
        floor["isRooftopAddition"] = True
        notes.append(note("rooftop-above-top-and-described", floor=floor_raw, words=rooftop_words.group()))
    elif above_top or rooftop_words:
        floor["isRooftopAddition"] = None
        said = (note("rooftop-said-above-top", floor=floor_raw) if above_top
                else note("rooftop-said-described", words=rooftop_words.group()))
        notes.append(note("rooftop-ask", said=said))
    if special_floor and not any(re.search(r"加蓋|地下", name) for name in special_floor):
        notes.append(note("special-floor-other", floors="、".join(special_floor)))

    living_rooms = None
    stated = LAYOUT_TEXT.search(f"{item.get('title') or ''}\n{description}")
    if stated:
        layout = parse_layout("".join(LAYOUT_DIGITS.get(c, c) for c in stated.group()))
        if counts.get("房間") in (None, layout["rooms"]):
            living_rooms = layout["livingRooms"]
        else:
            notes.append(note("layout-mismatch", stated=stated.group(), rooms=counts["房間"]))
    pet_fee = PET_SURCHARGE.search(description)
    if pet_fee:
        amount = f" NT${pet_fee.group(1)}" if pet_fee.group(1) else ""
        notes.append(note("pet-surcharge", amount=amount, words=pet_fee.group().strip()))

    return {
        "id": f"{SOURCE}-{slug}",
        "source": SOURCE,
        "sourceListingId": slug,
        "url": DETAIL_URL.format(slug),
        "title": item.get("title"),
        "rawPath": str((raw_dir(SOURCE) / f"{slug}.json").relative_to(INSTANCE_DIR)),
        "listingStatus": "active",
        "address": address,
        "district": district,
        "location": {"lat": lat, "lng": lng} if lat and lng else None,
        "locationPrecision": ("exact" if re.search(r"\d+號", address or "") else "street") if lat and lng else None,
        "locationSource": f"{SOURCE}-position" if lat and lng else None,
        "rentTwd": rent,
        "managementFeeTwd": fee,
        "managementFeeIncluded": fee_included,
        "parkingFeeTwd": None,
        "totalMonthlyTwd": rent + fee if rent and fee is not None else None,
        "depositMonths": number(fee_rows.get("押金")),
        "unitKind": kind,
        "buildingType": None,  # never stated (only an 電梯 feature badge)
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        "rooms": counts.get("房間"),
        "livingRooms": living_rooms,  # only from a stated layout such as 1房1廳
        "bathrooms": counts.get("浴室"),
        "balconies": balconies,
        "areaPing": area,
        # the site gives one 坪 figure without saying registered or usable; split units (A01/A02) are clearly not 權狀
        "areaKind": "listed-usable",
        "areaBreakdown": None,
        "hasElevator": tri("電梯" in every_item),
        "hasBalcony": True if balconies else None,
        "hasKitchen": tri("廚房" in every_item),
        "cookingAllowed": cooking_allowed(every_item),
        "furniture": groups.get("傢俱", []),
        "appliances": [name for name in groups.get("設施", []) if name != "廚房"],
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        "legalUse": None,
        "buildingAgeYears": None,
        "facing": None,
        "nearestTransit": None,
        "petsAllowed": False if "不可養寵物" in every_item else tri("可養寵物" in every_item),
        "taxDeductible": None,
        "householdRegistrationAllowed": None,
        "parking": None,
        "minimumLease": lease.group(1).strip() if lease else None,
        "decoration": None,
        "sourceTags": tags,
        "posterKind": "management-company",
        "postedAt": None,
        "updatedAt": None,
        "contact": {
            "name": None,
            "company": text(company.group(1)) if company else COMPANY,
            "phone": text(phone.group(1)) if phone else None,
            "line": None,
        },
        "description": description or None,
        "reviewNotes": notes,
        "jevInputs": {"layout": " ".join(f"{v}{k}" for k, v in counts.items()), "floor": floor_raw},
        "photoUrls": photos,
    }
