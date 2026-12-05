"""好房網 HouseFun: search.ashx (Base64 JSON wrapping an HTML fragment) + SSR detail pages, 1 request per second.

robots.txt allows everything except /search/detailprint.aspx, which we never request.
"""

from __future__ import annotations

import base64
import html
import json
import re
import sys
import time
import urllib.parse

import httpx

from ..common import INSTANCE_DIR, PoliteClient, city, list_snapshot, log, max_monthly_total, now_iso, raw_dir, read_json, search_districts, write_json
from ..jev_text import clean_text
from ..listing_rules import BUILDING_TYPES, deposit_months, number, parse_floor, parse_layout
from .source_helpers import UnavailableListings, district_in, html_text, load_site_table

SOURCE = "housefun"
NAME = "好房網"
PHOTO_HEADERS = {"Referer": "https://rent.housefun.com.tw/"}
BASE_URL = "https://rent.housefun.com.tw"
SEARCH_URL = f"{BASE_URL}/ashx/search/search.ashx"
DETAIL_URL = BASE_URL + "/rent/house/{id}/"
# search.ashx takes one district per request (AreaId2/AreaId3 are ignored). City and area ids per
# city come from the site's own search form; the site's own spelling of names is sent with them.
CITIES = load_site_table(__file__, "housefun_regions.json")
SUPPORTED_CITIES = frozenset(CITIES)
LIVE_VERIFIED_CITIES = frozenset({"臺北市", "新北市"})
# PurposeID: 1 整層住家, 2 獨立套房 (分租套房 and 雅房 are other ids we do not search)
PURPOSES = {"1": "whole-unit", "2": "independent-suite"}
# every field of objSearch in /bundles/searchjs; the handler wants all of them, unused ones empty
SEARCH_FIELDS = (
    "DataUnit DataType DataTab OrderBy OrderType CityId CityId2 CityId3 CityName CityName2 CityName3 AreaId AreaId2 "
    "AreaId3 AreaName AreaName2 AreaName3 PurposeID PriceRental PriceL PriceH MRTLine MRTLine2 MRTLine3 MRTLineName "
    "MRTLineName2 MRTLineName3 MRTStation MRTStation2 MRTStation3 MRTStationName MRTStationName2 MRTStationName3 "
    "SchoolType SchoolTypeName SchoolId SchoolName BuildingID BuildingName KeyWord KWkind KWID KWCounty KWDistrict "
    "NotRequiredOtherFeeID NotRequiredEquipmentID NotRequiredBaseMent Room LevelGroundID CaseTypeID AgentPositionID "
    "CaseFromFloor CaseToFloor BuildYear BuildYearL BuildYearH chkOTLimSex OTLimSex OTParkingSpace OTLimWithLandlord "
    "OTLimPet TGType EquipmentID PMPage BrowseMode CenterLat CenterLng SID Distance SearchList MemberID MainShopID "
    "AgentName LandlordNo"
).split()
PHOTO_SIZE = "1024/0"  # the largest size the image server returns (0/0 is a 404)
POSTER_KINDS = {"仲介": "agent", "房東": "landlord", "代理人": "other"}
EXTRA_BUILDING_TYPES = {"無電梯公寓": "walk-up-apartment", "透天": "townhouse"}
COMPANY = re.compile(r"^(.*(?:公司|直營店|加盟店|分店|店|事務所|房屋|不動產))(.*)$")


# --- search.ashx ------------------------------------------------------------------

def encode(value: str) -> str:
    return urllib.parse.quote(base64.b64encode(str(value).encode()).decode(), safe="")


def decode(value: str) -> str:
    return base64.b64decode(urllib.parse.unquote(value)).decode()


def client() -> PoliteClient:
    return PoliteClient(min_interval=1.0, referer=f"{BASE_URL}/search/search.aspx")


def polite_post(http: PoliteClient, url: str, content: str) -> httpx.Response:
    """PoliteClient.post: same 1 s pacing and retry/backoff (transport errors, 429, 5xx) as get()."""
    return http.post(url, content=content.encode(), headers={
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "X-Requested-With": "XMLHttpRequest"})


def search_conditions(district: str, purpose: str, page: int) -> dict[str, str]:
    max_total = max_monthly_total()
    site_city = CITIES[city()]
    area = site_city["areas"][district]
    return {
        "DataUnit": "1", "CityId": site_city["cityId"], "CityName": site_city["siteName"],
        "AreaId": str(area["id"]), "AreaName": area["siteName"],
        "PurposeID": purpose,
        "PriceH": str(max_total),  # rent only; management fee is checked after normalize
        "NotRequiredBaseMent": "1",
        # 電梯大樓 only: every other CaseTypeID (無電梯公寓, 透天, 別墅) fails the elevator requirement,
        # and the site has no 華廈 type; the elevator tick box (EquipmentID) is too often left empty to filter on
        "CaseTypeID": "2",
        "PMPage": str(page),
    }


def search_page(http: PoliteClient, conditions: dict[str, str]) -> dict[str, str]:
    package = {"Method": encode("INQUIRE"), "Data": {f: encode(conditions.get(f, "")) for f in SEARCH_FIELDS}}
    response = polite_post(http, SEARCH_URL, "RequestPackage=" + json.dumps(package, separators=(",", ":")))
    response.raise_for_status()
    body = response.json()
    if decode(body.get("Status", "")) != "1":
        raise RuntimeError(f"{SOURCE}: search failed: {decode(body.get('StatusMessage', ''))}")
    return {key: decode(value) for key, value in (body.get("Data") or {}).items()}


def parse_list(content: str, district: str, purpose: str) -> list[dict]:
    """One dict per search result; the promoted slot (article.DataL1st) repeats on every page and is skipped."""
    items = []
    for article in re.findall(r'<article class="DataList[ "].*?</article>', content, re.S):
        listing_id = re.search(r'/rent/house/(\d+)/', article)
        if not listing_id:
            continue
        info = {html_text(k, keep_lines=False).rstrip("："): html_text(v, keep_lines=False) for k, v in re.findall(
            r'<span class="title">([^<]*)</span>\s*<span class="infos[^"]*">([^<]*)</span>', article)}
        poster = re.search(r'<li class="InfoList">\s*<span class="infos">([^<：]*)：([^<]*)</span>', article)
        lat_lng = re.search(r"LatLng=([\d.]+),([\d.]+)", article)
        title = re.search(r'<h3 class="title"><a [^>]*title="([^"]*)"', article)
        items.append({
            "id": listing_id.group(1),
            "title": html.unescape(title.group(1)) if title else None,
            "address": html_text((re.search(r'<address class="addr">(.*?)</address>', article) or [None, ""])[1], keep_lines=False),
            "layout": html_text((re.search(r'<span class="level">(.*?)</span>', article) or [None, ""])[1], keep_lines=False),
            "floor": html_text((re.search(r'<span class="pattern">(.*?)</span>', article) or [None, ""])[1], keep_lines=False).replace("樓層：", ""),
            "rentTwd": int(number(info.get("租金")) or 0) or None,
            "areaPing": number(info.get("坪數")),
            "posterRole": poster.group(1) if poster else None,
            "posterName": poster.group(2) if poster else None,
            "updated": info.get("更新"),
            "lat": float(lat_lng.group(1)) if lat_lng else None,
            "lng": float(lat_lng.group(2)) if lat_lng else None,
            "photoCount": int(number((re.search(r"(\d+) 張照片", article) or [None, ""])[1]) or 0),
            "district": district,
            "purposeId": purpose,
        })
    return items


def fetch_list() -> dict[str, dict]:
    http = client()
    items: dict[str, dict] = {}
    for district in search_districts():
        for purpose in PURPOSES:
            page, pages = 1, 1
            while page <= pages:
                data = search_page(http, search_conditions(district, purpose, page))
                pages = int((data.get("PageCount") or "1/1").split("/")[-1] or 1)
                for item in parse_list(data.get("SearchContent", ""), district, purpose):
                    items.setdefault(item["id"], item)
                log(f"{SOURCE}: {district} purpose {purpose} page {page}/{pages}, {data.get('HouseCount')} results")
                page += 1
    max_total = max_monthly_total()
    items = {k: v for k, v in items.items() if not v["rentTwd"] or v["rentTwd"] <= max_total}
    write_json(list_snapshot(SOURCE), {
        "fetchedAt": now_iso(), "search": {"districts": search_districts(), "purposes": list(PURPOSES), "caseType": "2", "maxRent": max_total},
        "total": len(items), "items": items})
    log(f"{SOURCE}: {len(items)} listings in the list")
    return items


# --- detail pages ------------------------------------------------------------------

def between(page: str, start: str, *ends: str) -> str:
    """page[start:first of ends that follows]; sections such as 屋況說明 are missing on some pages."""
    i = page.find(start)
    if i < 0:
        return ""
    for end in ends:
        j = page.find(end, i + len(start))
        if j > 0:
            return page[i:j]
    return ""


def detail_fragments(page: str) -> dict[str, str]:
    """Keep only the parts normalize reads, not the whole page."""
    return {
        "header": between(page, '<div class="hotWrap both">', '<div class="conts conts01 both">'),
        "summary": between(page, '<div class="DataWrap">', '<div class="photoWrap">'),
        "governmentInfo": between(page, '<div Class="conts conts02a">', '<div class="conts conts02">'),
        "houseInfo": between(page, '<div class="conts conts02">', '<div id="divDes"', '<div id="divPic"'),
        "description": between(page, '<div id="videoplayer"', '<div id="divPic"'),
        # also holds the map script (var CoordinateX/CoordinateY)
        "photos": between(page, '<div id="divPic"', '<div class="conts conts05', '<div class="l-side">'),
        "contact": between(page, '<aside class="contactWrap">', '<fieldset'),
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
            or raw.get("listItem", {}).get("rentTwd") != item.get("rentTwd")
        ):
            todo.append(listing_id)
    log(f"{SOURCE}: details pending {len(todo)}, this run {min(len(todo), max_details)}")
    http = client()
    started = time.time()
    for done, listing_id in enumerate(todo[:max_details], 1):
        response = http.get(DETAIL_URL.format(id=listing_id))
        if response.status_code == 404 or "noobject" in str(response.url):  # taken down since the list fetch
            unavailable.mark(listing_id, snapshot["items"][listing_id])
            continue
        response.raise_for_status()
        unavailable.clear(listing_id)
        write_json(raw_dir(SOURCE) / f"{listing_id}.json", {
            "fetchedAt": now_iso(),
            "fetchedAtEpoch": time.time(),
            "listItem": snapshot["items"][listing_id],
            "detail": detail_fragments(response.text),
        })
        if done % 25 == 0:
            eta = (time.time() - started) / done * (min(len(todo), max_details) - done)
            log(f"{SOURCE}: details {done}/{min(len(todo), max_details)}, ETA {eta / 60:.1f} min")
    return max(0, len(todo) - max_details)


# --- normalize ---------------------------------------------------------------------

def stated(value: str | None) -> str | None:
    """'--' and '' mean the poster left the field empty."""
    value = (value or "").strip()
    return None if value in ("", "--", "無資料") else value


def labelled(fragment: str) -> dict[str, str]:
    """'租　　金：' / '<td class="title">屋　　齡</td>' rows -> {'租金': value text}."""
    values: dict[str, str] = {}
    pairs = re.findall(r'<span class="title">([^<]*)</span>\s*<(?:span|address) class="value[^"]*">(.*?)</(?:span|address)>\s*</li>',
                       fragment, re.S)
    pairs += re.findall(r'<td [Cc]lass="title">([^<]*)</td>\s*<td[^>]*[Cc]lass="values?">(.*?)</td>', fragment, re.S)
    for label, value in pairs:
        key = re.sub(r"[\s　：:]", "", html.unescape(label))
        values.setdefault(key, value)
    return values


def ticked(fragment: str | None) -> tuple[list[str], list[str]]:
    """span.tableData has / nohas -> (ticked, unticked)."""
    marks = re.findall(r'<span class="tableData (has|nohas)">([^<]*)</span>', fragment or "")
    return [n for kind, n in marks if kind == "has"], [n for kind, n in marks if kind == "nohas"]


def yes_no(value: str | None, yes: str = "可", no: str = "不可") -> bool | None:
    value = stated(value)
    return True if value == yes else (False if value == no else None)


def management_fee(other_fees: str | None, title: str, description: str) -> tuple[int | None, bool | None]:
    """(managementFeeTwd, managementFeeIncluded). 其他費用 lists what the tenant pays on top of rent, without amounts."""
    words = f"{title} {description}"
    if re.search(r"(?<![不未])含管理費|管理費[已]?含(?!於)|租金含.{0,6}管理費", words) and not re.search(r"不含管理費|管理費另計", words):
        return 0, True
    amount = re.search(r"管理費[^\d，。,；;]{0,8}?([\d,]{3,6})\s*元", description)
    if amount:
        return int(amount.group(1).replace(",", "")), False
    if other_fees is None:
        return None, None
    if "管理費" in other_fees:
        return None, False  # paid separately, amount not stated: total unknown
    return 0, None  # no separate management fee listed


def split_contact(value: str | None) -> tuple[str | None, str | None]:
    value = stated(html_text(value or "", keep_lines=False))
    if not value:
        return None, None
    match = COMPANY.match(value)
    if match:
        return (match.group(2).strip() or None), match.group(1).strip()
    return value, None


def updated_at(header: str) -> str | None:
    match = re.search(r"更新日期：(\d{4})/(\d{1,2})/(\d{1,2}) (\d{1,2}):(\d{2})", header)
    if not match:
        return None
    y, mo, d, h, mi = (int(g) for g in match.groups())
    return f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:00+08:00"


def normalize(raw: dict) -> dict:
    item, detail = raw["listItem"], raw["detail"]
    listing_id = str(item["id"])
    summary = {k: html_text(v, keep_lines=False) for k, v in labelled(detail.get("summary", "")).items()}
    house_html = labelled(detail.get("houseInfo", ""))
    house = {k: html_text(v, keep_lines=False) for k, v in house_html.items()}
    government = {k: html_text(v, keep_lines=False) for k, v in labelled(detail.get("governmentInfo", "")).items()}
    contact_html = detail.get("contact", "")

    heading = html_text((re.search(r'<h2 class="title">(.*?)</h2>', detail.get("header", ""), re.S) or [None, ""])[1], keep_lines=False)
    title = re.sub(r"\s*\(房屋編號：[^)]*\)\s*$", "", heading) or item.get("title")
    description = clean_text(detail.get("description"))  # the fragment starts after the video-player boilerplate
    remark = stated(house.get("補充說明"))
    if remark and remark != "無":
        description = f"{description} 補充說明：{remark}".strip()

    address = stated(summary.get("地址")) or item.get("address") or None
    if address:
        address = address.replace("租金行情", "").strip()
    district = item.get("district") or district_in(address, city())
    lat, lng = item.get("lat"), item.get("lng")
    if not (lat and lng):  # the detail page's map script; '0' when the poster set no pin
        x = re.search(r"CoordinateX = '([\d.]+)'", detail.get("photos", ""))
        y = re.search(r"CoordinateY = '([\d.]+)'", detail.get("photos", ""))
        lat, lng = (float(y.group(1)), float(x.group(1))) if x and y else (None, None)

    rent = int(number(summary.get("租金")) or 0) or item.get("rentTwd")
    other_fees = stated(summary.get("其他費用"))
    manage_fee, manage_included = management_fee(other_fees, title or "", description)
    total = rent + manage_fee if rent and manage_fee is not None else None

    floor_text = stated(summary.get("樓層")) or stated(item.get("floor"))
    floor_text = re.sub(r"\s+", "", floor_text or "").replace("樓", "") or None
    floor = parse_floor(floor_text)
    rooftop = yes_no(house.get("頂樓加蓋"), "是", "否")
    if floor["isRooftopAddition"] is not True and rooftop is not None:
        floor["isRooftopAddition"] = rooftop
    layout_text = stated(summary.get("建物格局")) or item.get("layout") or ""
    layout = parse_layout(layout_text)
    if layout["bathrooms"] == 0:  # '0衛' is the form's empty default, not a statement
        layout["bathrooms"] = None

    shape = stated(summary.get("型態"))
    building_type = BUILDING_TYPES.get(shape or "") or EXTRA_BUILDING_TYPES.get(shape or "") or shape
    facilities, _ = ticked(house_html.get("公共設施"))
    if "電梯" in facilities or building_type in ("elevator-building", "mid-rise-with-elevator"):
        has_elevator: bool | None = True
    elif building_type in ("walk-up-apartment", "townhouse"):
        has_elevator = False  # 公寓 / 透天 with 電梯 unticked: the type itself says no elevator
    else:
        has_elevator = None  # an unticked box is not a statement

    poster_role = stated(html_text((re.search(r"聯絡人身分：</span>\s*<span class=\"val\">([^<]*)", contact_html) or [None, ""])[1], keep_lines=False)) \
        or item.get("posterRole")
    poster_kind = next((kind for word, kind in POSTER_KINDS.items() if word in (poster_role or "")), "other")
    contact_name, company = split_contact((re.search(r'id="spanAgent">([^<]*)', contact_html) or [None, None])[1]
                                          or item.get("posterName"))
    phones = re.findall(r"\d[\d-]{7,}\d", html_text((re.search(r'<span class="tel">(.*?)<span class="info">',
                                                       detail.get("summary", ""), re.S) or [None, ""])[1], keep_lines=False))

    registered_area = number(stated(government.get("權狀面積")))
    listed_area = number(stated(summary.get("坪數"))) or item.get("areaPing")
    transit = re.search(r"近捷運站：（([^）]*)）", house.get("附近交通", ""))
    appliances, _ = ticked(house_html.get("設備"))
    furniture, _ = ticked(house_html.get("家具"))
    tags = [f"{k}：{house[k]}" for k in ("身分要求", "性別限制", "管理方式") if stated(house.get(k)) and house[k] not in ("不限", "男女皆可")]
    photos = re.findall(r'https://pic\.hfcdn\.com/res/DrawImage/ShowPic/\d+/\d+/([^"?]+)', detail.get("photos", ""))

    return {
        "id": f"{SOURCE}-{listing_id}",
        "source": SOURCE,
        "sourceListingId": listing_id,
        "url": DETAIL_URL.format(id=listing_id),
        "title": title,
        "rawPath": str((raw_dir(SOURCE) / f"{listing_id}.json").relative_to(INSTANCE_DIR)),
        # an older raw page stays on disk after the listing is taken down (noobject): not active any more
        "listingStatus": "removed" if listing_id in UnavailableListings(SOURCE) else "active",
        "address": address,
        "district": district,
        "location": {"lat": lat, "lng": lng} if lat and lng else None,
        "locationPrecision": "exact" if re.search(r"\d+號", address or "") else "street",
        "locationSource": "housefun-position" if lat and lng else None,
        "rentTwd": rent or None,
        "managementFeeTwd": manage_fee,
        "managementFeeIncluded": manage_included,
        "parkingFeeTwd": None,
        "totalMonthlyTwd": total,
        "depositMonths": deposit_months(stated(summary.get("押金"))),
        # searched PurposeID 1 (整層住家) / 2 (獨立套房); the pipeline overrules shared flats posted as whole units
        "unitKind": PURPOSES.get(item.get("purposeId") or "", None),
        "buildingType": building_type,
        "floor": floor["floor"],
        "totalFloors": floor["totalFloors"],
        **layout,
        # the government 權狀面積 when the site has it; otherwise the poster's 坪數, which agents give as 權狀坪
        "areaPing": registered_area or listed_area,
        "areaKind": "registered" if registered_area or poster_kind == "agent" else "listed-usable",
        "areaBreakdown": None,
        "hasElevator": has_elevator,
        "hasBalcony": True if layout["balconies"] else (False if layout["balconies"] == 0 else None),
        "hasKitchen": None,  # Jev reads it from the text; 開伙 可 is the fallback
        "cookingAllowed": yes_no(house.get("開伙")),
        "furniture": furniture,
        "appliances": appliances,
        "isRooftopAddition": floor["isRooftopAddition"],
        "isBasement": floor["isBasement"],
        "legalUse": stated(government.get("法定用途")),
        "buildingAgeYears": number(stated(house.get("屋齡"))) or None,  # "0年" is the form's empty value
        "facing": stated(house.get("朝向")),
        "nearestTransit": None,  # the site gives walking minutes, not meters: {"name", "meters"} cannot be filled
        "petsAllowed": yes_no(house.get("養寵物")),
        "taxDeductible": None,
        "householdRegistrationAllowed": None,
        "parking": stated(house.get("車位")),
        "minimumLease": stated(house.get("最短租期")),
        "decoration": None,
        "sourceTags": tags + ([f"近捷運：{transit.group(1)}"] if transit else []),
        "posterKind": poster_kind,
        "postedAt": None,
        "updatedAt": updated_at(detail.get("header", "")),
        "contact": {
            "name": contact_name,
            "company": company,
            "phone": phones[0] if phones else None,
            "line": None,
        },
        "description": description,
        "jevInputs": {"layout": layout_text, "floor": floor_text or ""},
        "photoUrls": [f"https://pic.hfcdn.com/res/DrawImage/ShowPic/{PHOTO_SIZE}/{path}" for path in dict.fromkeys(photos)],
    }
