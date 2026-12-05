"""Source-independent parsing helpers and text rules applied to every listing.

The text rules catch what a site's own checkboxes get wrong (a shop posted as a
flat, "no cooking" under a ticked 可開伙, a subsidised price). They never guess:
when in doubt a field becomes null (needs review) and a note says why.
"""

from __future__ import annotations

import re

from . import jev_text
from .messages import note

# --- parsing helpers -----------------------------------------------------------

CHINESE_DIGITS = {"一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6}
BUILDING_TYPES = {"電梯大樓": "elevator-building", "華廈": "mid-rise-with-elevator",
                  "公寓": "walk-up-apartment", "透天厝": "townhouse", "別墅": "townhouse"}
REGULAR_BUILDINGS = ("elevator-building", "mid-rise-with-elevator")


def number(text: str | None) -> float | None:
    match = re.search(r"\d+(?:\.\d+)?", (text or "").replace(",", ""))
    return float(match.group()) if match else None


def deposit_months(text: str | None) -> float | None:
    if not text:
        return None
    for char, value in CHINESE_DIGITS.items():
        if char + "個月" in text:
            return value
    return number(text) if "月" in text else None


def parse_floor(text: str | None) -> dict:
    """'10F/13F', 'B1/5F', '頂層加蓋/5F', '整棟/4F' -> floor, totalFloors, flags."""
    result: dict[str, int | bool | None] = {"floor": None, "totalFloors": None, "isBasement": None, "isRooftopAddition": None}
    if not text:
        return result
    current, _, total = text.partition("/")
    total_number = number(total)
    result["totalFloors"] = int(total_number) if total_number else None
    if "加蓋" in current or "頂" in current:
        result["isRooftopAddition"] = True
        result["isBasement"] = False
    elif current.upper().startswith("B"):
        result["isBasement"] = True
        result["isRooftopAddition"] = False
        result["floor"] = -int(number(current) or 1)
    elif (current_number := number(current)) is not None:
        result["floor"] = int(current_number)
        result["isBasement"] = False
        result["isRooftopAddition"] = False
    return result


def parse_layout(text: str | None) -> dict:
    def count(unit: str):
        match = re.search(rf"(\d+){unit}", text or "")
        return int(match.group(1)) if match else None
    return {"rooms": count("房"), "livingRooms": count("廳"), "bathrooms": count("衛"), "balconies": count("陽台")}


# --- text rules ----------------------------------------------------------------

STOREFRONT_KEYWORDS = re.compile(r"店面|店舖|店鋪|商用空間|營業用")
# Ground-floor units with these words are often shops or salons: needs review.
GROUND_FLOOR_BUSINESS_KEYWORDS = re.compile(r"商登|可登記|美容|美甲|髮廊|工作室|營業")
# 法定用途 values that are not housing (591 商業用, 住商 一般事務所, 工業用 …)
NON_RESIDENTIAL_LEGAL_USE = re.compile(r"商業|事務所|辦公|工業|廠房|店舖|店鋪")
OFFICE_USE_KEYWORDS = re.compile(r"使用用途[為：:\s]*一般事務所|辦公室使用|僅供辦公")
RENT_IN_DESCRIPTION = re.compile(r"(?:月租|租金)[^\d]{0,6}([0-9][0-9,]{3,6})\s*元?")
NO_COOKING_KEYWORDS = re.compile(r"禁開伙|禁止開伙|不可開伙|不能開伙|無法開伙|沒有廚房|無廚房")
# whether the occupants fit is decided in criteria.occupants_fit (config.json criteria.occupants)
OCCUPANCY_LIMIT_KEYWORDS = re.compile(r"限單身|限單人|限一人|限1人|僅限一人|限女|女性限定|限男|男性限定")


def occupancy_limit(keyword: str) -> dict:
    """'限女' -> {"maxPeople": None, "gender": "female"}; '限單身' -> {"maxPeople": 1, "gender": None}."""
    if "女" in keyword:
        return {"maxPeople": None, "gender": "female"}
    if "男" in keyword:
        return {"maxPeople": None, "gender": "male"}
    return {"maxPeople": 1, "gender": None}
SHARED_UNIT_KEYWORDS = re.compile(r"共生宅|共居|雅房|按房數|依房數|分租套房")


def resolve_unit_kind(source_kind: str | None, jev: dict | None, title: str, description: str) -> str | None:
    """Sites let shared flats (共生宅) be posted as whole units; Jev and keywords overrule.

    Jev splits "shared" over two options, so judge their sum, not the top answer.
    """
    answers = (jev or {}).get("answers", {})
    probabilities = ((jev or {}).get("probabilities") or {}).get("unit_kind") or {}
    if answers.get("unit_kind") in ("shared_suite", "room"):
        return jev_text.UNIT_KIND_LABELS[answers["unit_kind"]]
    if probabilities.get("shared_suite", 0) + probabilities.get("room", 0) >= 0.5:
        larger = max(("shared_suite", "room"), key=lambda k: probabilities.get(k, 0))
        return jev_text.UNIT_KIND_LABELS[larger]
    if SHARED_UNIT_KEYWORDS.search(f"{title} {description}"):
        return None  # needs review
    return source_kind


# 樓中樓: posters always advertise it, so a listing that does not say so is not one.
DUPLEX_KEYWORDS = re.compile(r"樓中樓|複層|夾層")
DUPLEX_UNSURE_PROBABILITY = 0.3


def resolve_duplex(listing: dict, jev: dict | None) -> bool | None:
    """True when the text or Jev says 樓中樓; null when Jev leans yes but is not sure."""
    text = f"{listing.get('title') or ''} {'、'.join(listing.get('sourceTags') or [])} {listing.get('description') or ''}"
    if listing.get("isDuplex") is True or DUPLEX_KEYWORDS.search(text):
        return True
    answers = (jev or {}).get("answers", {})
    if "duplex" not in answers:
        return listing.get("isDuplex")  # not asked yet (no Jev run): keep what the source says
    if answers["duplex"] == "yes":
        return True
    yes = (((jev or {}).get("probabilities") or {}).get("duplex") or {}).get("yes", 0)
    return None if answers["duplex"] is None and yes >= DUPLEX_UNSURE_PROBABILITY else False


def exclusion_flag(structural: bool | None, jev_label: str | None, default_when_regular: bool) -> bool | None:
    """Combine a structural fact, a Jev answer and a safe default into a tri-state flag."""
    if jev_text.to_tri_state(jev_label) is True or structural is True:
        return True
    if structural is False or default_when_regular:
        return False
    return jev_text.to_tri_state(jev_label)


def apply_text_rules(listing: dict) -> None:
    """Set isStorefront, nonResidentialUse, describedRentTwd and adjust hasKitchen, adding reviewNotes."""
    title, description = listing.get("title") or "", listing.get("description") or ""
    notes = listing.setdefault("reviewNotes", [])

    # the description wins over the site's checkbox when they disagree
    no_cooking = NO_COOKING_KEYWORDS.search(description)
    if listing.get("hasKitchen") and no_cooking:
        listing["hasKitchen"] = None
        notes.append(note("kitchen-no-cooking", words=no_cooking.group()))

    # the listed price is sometimes the amount after rent subsidies; the description has the real rent
    rent = listing.get("rentTwd")
    described = [int(v.replace(",", "")) for v in RENT_IN_DESCRIPTION.findall(description)]
    higher_rent = max((v for v in described if rent and rent * 1.1 < v < 200_000), default=None)
    listing["describedRentTwd"] = higher_rent
    if higher_rent:
        notes.append(note("price-described-rent", described=higher_rent, listed=int(rent or 0)))

    # shops get posted as flats; the title says so when it is one
    # a source that states the current use is a shop (e.g. 21世紀 現況 [店面]) keeps that
    storefront: bool | None = listing.get("isStorefront") is True or bool(STOREFRONT_KEYWORDS.search(title))
    if not storefront and listing.get("floor") == 1 and GROUND_FLOOR_BUSINESS_KEYWORDS.search(f"{title} {description}"):
        storefront = None  # needs review
    listing["isStorefront"] = storefront

    occupancy = OCCUPANCY_LIMIT_KEYWORDS.search(f"{title} {description}")
    listing["occupancyLimit"] = occupancy_limit(occupancy.group()) if occupancy else None
    if occupancy:
        notes.append(note("occupancy-limit", words=occupancy.group()))

    # commercial legal use or an office-only description: someone has to ask
    office_use = OFFICE_USE_KEYWORDS.search(description)
    legal_use = listing.get("legalUse") or ""
    non_residential_legal = bool(NON_RESIDENTIAL_LEGAL_USE.search(legal_use))
    listing["nonResidentialUse"] = bool(non_residential_legal or office_use)
    if office_use:
        notes.append(note("use-office-description", words=office_use.group()))
    elif non_residential_legal:
        notes.append(note("use-non-residential-legal", legal_use=legal_use))
