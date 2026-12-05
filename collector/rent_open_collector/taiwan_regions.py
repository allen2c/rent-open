"""Taiwan's 22 cities and counties, their districts (鄉鎮市區) and 3-digit postal codes.

The table (taiwan_regions.json) uses the official 臺 spelling. Sites write 台 as
often as 臺, so every lookup normalizes 台 -> 臺 first.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

TABLE_PATH = Path(__file__).with_name("taiwan_regions.json")
# '新北市板橋區…', 'TW 台北市…', '220新北市…': an optional country/zip prefix, then the city or county
ADDRESS_PREFIX = re.compile(r"^\s*(?:TW|台灣|臺灣)?\s*\d{0,6}\s*")


def normalize(name: str) -> str:
    """'台北市' -> '臺北市', '台西鄉' -> '臺西鄉'; full-width spaces ('東　區') are dropped."""
    return re.sub(r"[\s　]", "", name or "").replace("台", "臺")


@cache
def _table() -> dict[str, dict]:
    data = json.loads(TABLE_PATH.read_text())
    return {city["name"]: city for city in data["cities"]}


def city_names() -> list[str]:
    return list(_table())


def english_name(city: str) -> str:
    return _table()[normalize(city)]["english"]


def districts(city: str) -> list[str]:
    """Every district of `city`, in postal-code order."""
    return [d["name"] for d in _city(city)["districts"]]


def zip_code(city: str, district: str) -> str:
    """'臺北市', '大安區' -> '106'."""
    wanted = normalize(district)
    for entry in _city(city)["districts"]:
        if entry["name"] == wanted:
            return entry["zip"]
    raise ValueError(_unknown_district_message(city, [district]))


def zip_codes(city: str, names: list[str]) -> list[str]:
    """Postal codes of `names`, sorted and without repeats (新竹市 and 嘉義市 share one code)."""
    return sorted({zip_code(city, name) for name in names})


def _city(city: str) -> dict:
    found = _table().get(normalize(city))
    if found is None:
        raise ValueError(f"unknown city or county {city!r}; valid names: {', '.join(city_names())}")
    return found


def _unknown_district_message(city: str, unknown: list[str]) -> str:
    return (f"unknown district(s) {', '.join(unknown)} in {normalize(city)}; "
            f"valid names: {', '.join(districts(city))}")


def validate(city: str, names: list[str]) -> None:
    """Raise ValueError naming the valid choices when the city or a district is not in the table."""
    _city(city)
    valid = set(districts(city))
    unknown = [name for name in names if normalize(name) not in valid]
    if unknown:
        raise ValueError(_unknown_district_message(city, unknown))


def split_address(address: str | None, default_city: str | None = None) -> tuple[str | None, str | None, str]:
    """'TW台北市中山區民生東路一段' -> ('臺北市', '中山區', '民生東路一段').

    Without a city prefix the district is looked up in `default_city`. Unknown
    parts come back as None and the rest of the text is returned unchanged.
    """
    text = ADDRESS_PREFIX.sub("", normalize(address or ""))
    city = next((name for name in _table() if text.startswith(name)), None)
    if city:
        text = text[len(city):]
    elif default_city:
        city_for_district = normalize(default_city)
        district = _district_prefix(city_for_district, text)
        return (city_for_district, district, text[len(district):]) if district else (None, None, text)
    else:
        return None, None, text
    district = _district_prefix(city, text)
    return city, district, text[len(district or ""):]


def _district_prefix(city: str, text: str) -> str | None:
    # longest first, so 中區 does not shadow 中西區 and 東區 does not shadow 東勢區
    for name in sorted(districts(city), key=len, reverse=True):
        if text.startswith(name):
            return name
    return None


def district_of(address: str | None, city: str | None = None) -> str | None:
    """The district of an address in `city` (any city when None); None when the address is elsewhere."""
    found_city, district, _ = split_address(address, default_city=city)
    if city and found_city != normalize(city):
        return None
    return district
