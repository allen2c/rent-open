"""Review notes the collector writes into listings, in the configured locale.

Each note is looked up by key and formatted with named values. Quoted text
from a listing (「…」) stays as the site wrote it, in Chinese.
"""

from __future__ import annotations

from .common import locale

MESSAGES: dict[str, dict[str, str]] = {
    # --- shared text rules (listing_rules.apply_text_rules) ---
    "kitchen-no-cooking": {
        "zh-TW": "廚房：描述寫「{words}」，但刊登勾了可開伙",
        "en": "Kitchen: the description says 「{words}」 but the listing ticks cooking allowed",
    },
    "price-described-rent": {
        "zh-TW": "價格：描述寫月租 {described:,} 元，比刊登價格 {listed:,} 元高（可能是補貼後或長短租價）",
        "en": "Price: the description gives a monthly rent of {described:,} TWD, above the listed {listed:,} TWD "
              "(the listed price may be after a subsidy, or a long-lease price)",
    },
    "occupancy-limit": {
        "zh-TW": "入住限制：刊登寫「{words}」",
        "en": "Occupancy limit: the listing says 「{words}」",
    },
    "use-office-description": {
        "zh-TW": "用途：描述寫「{words}」",
        "en": "Use: the description says 「{words}」",
    },
    "use-non-residential-legal": {
        "zh-TW": "用途：法定用途是{legal_use}，要問能否設籍、住家使用",
        "en": "Use: the legal use is {legal_use}; ask whether it can be lived in and registered as a residence",
    },
    # --- management fee ---
    "fee-not-stated": {
        "zh-TW": "管理費：網站沒寫管理費，總價要問",
        "en": "Management fee: the site does not state it; ask for the monthly total",
    },
    "fee-not-stated-ask-operator": {
        "zh-TW": "管理費：網站沒寫管理費金額，總價要問業者",
        "en": "Management fee: the site gives no amount; ask the operator for the monthly total",
    },
    "fee-and-deposit-not-stated": {
        "zh-TW": "管理費：網站沒寫管理費（也沒寫押金），總價要問業者",
        "en": "Management fee: the site states neither the fee nor the deposit; ask the operator for the monthly total",
    },
    "fee-managed-building-not-stated": {
        "zh-TW": "管理費：刊登寫「{words}」但沒寫管理費，月總價暫以租金計，要問",
        "en": "Management fee: the listing says 「{words}」 but gives no fee; the monthly total counts rent only for now; ask",
    },
    "fee-per-ping": {
        "zh-TW": "管理費：刊登寫每坪 {rate} 元{estimate}，月總價待確認",
        "en": "Management fee: the listing says {rate} TWD per ping{estimate}; the monthly total needs checking",
    },
    "fee-per-ping-estimate": {
        "zh-TW": "，以權狀 {area:g} 坪估算約 {amount:,} 元",
        "en": ", about {amount:,} TWD for the registered {area:g} ping",
    },
    "fee-other-monthly": {
        "zh-TW": "其他月費：另有{fees} 元（不算進總價）",
        "en": "Other monthly fees: {fees} TWD on top (not counted in the total)",
    },
    # --- price ---
    "price-cut": {
        "zh-TW": "價格：原價 {original:,} 元，降價後 {rent:,} 元",
        "en": "Price: cut from {original:,} TWD to {rent:,} TWD",
    },
    "rent-range": {
        "zh-TW": "類型：列表租金是區間（{price}），可能是分租房間，要問是否整層出租",
        "en": "Type: the list shows a rent range ({price}), so rooms may be let separately; ask whether the whole flat is let",
    },
    # --- use and building ---
    "use-site-status": {
        "zh-TW": "用途：網站現況寫「{status}」",
        "en": "Use: the site gives the current use as 「{status}」",
    },
    "use-site-usages": {
        "zh-TW": "用途：{site}標示為{usages}，要問是否可住",
        "en": "Use: the site labels it {usages}; ask whether it can be lived in",
    },
    "unregistered-building": {
        "zh-TW": "產權登記：否（可能是未登記的增建），要問",
        "en": "Title registration: no (possibly an unregistered addition); ask",
    },
    "building-type-walk-up-mismatch": {
        "zh-TW": "建築類型：網站寫公寓，但有 {floors} 層樓或電梯，要確認",
        "en": "Building type: the site says walk-up apartment, but it has {floors} floors or an elevator; check",
    },
    "elevator-not-ticked": {
        "zh-TW": "電梯：網站寫大樓，但公共設施沒勾電梯，要確認",
        "en": "Elevator: the site says elevator building, but the elevator is not ticked under shared facilities; check",
    },
    "operator-test-account": {
        "zh-TW": "業者：名稱是「{company}」，可能是 JGB 上的測試資料",
        "en": "Operator: named 「{company}」, possibly test data on JGB",
    },
    # --- floor, rooftop additions, layout ---
    "floor-above-top": {
        "zh-TW": "樓層：網站寫「{floor}」，在頂樓之上，應是頂樓加蓋",
        "en": "Floor: the site says 「{floor}」, above the top floor, so it is likely a rooftop addition",
    },
    "rooftop-includes-addition": {
        "zh-TW": "頂加：網站寫「{words}」，要問加蓋部分是不是主要居住空間",
        "en": "Rooftop addition: the site says 「{words}」; ask whether the added part is the main living space",
    },
    "layout-added-rooms": {
        "zh-TW": "格局：網站寫「{layout}」{added}，要問加蓋的房間是夾層、外推還是隔間；類型與違法隔間待確認",
        "en": "Layout: the site says 「{layout}」{added}; ask whether the added rooms are a mezzanine, an extension "
              "or partitions; unit type and illegal partitioning need checking",
    },
    "layout-added-rooms-detail": {
        "zh-TW": "（加蓋格局「{added}」）",
        "en": " (added layout 「{added}」)",
    },
    "partial-rental": {
        "zh-TW": "類型：出租 {rented:g} 坪，只占權狀 {registered:g} 坪的一部分，可能是整層隔出的套房",
        "en": "Type: {rented:g} ping let out of {registered:g} registered ping, possibly a suite cut out of a larger flat",
    },
    "special-floor-rooftop": {
        "zh-TW": "頂加：網站「特殊樓層」勾選「{floors}」",
        "en": "Rooftop addition: the site ticks 「{floors}」 under special floor",
    },
    "special-floor-basement": {
        "zh-TW": "地下室：網站「特殊樓層」勾選「{floors}」",
        "en": "Basement: the site ticks 「{floors}」 under special floor",
    },
    "special-floor-other": {
        "zh-TW": "樓層：網站「特殊樓層」寫「{floors}」，要確認",
        "en": "Floor: the site lists 「{floors}」 under special floor; check",
    },
    "rooftop-above-top-and-described": {
        "zh-TW": "頂加：網站寫「{floor}」（樓層比總樓層高），描述寫「{words}」",
        "en": "Rooftop addition: the site says 「{floor}」 (above the top floor) and the description says 「{words}」",
    },
    "rooftop-ask": {
        "zh-TW": "頂加：{said}，要問是不是頂樓加蓋",
        "en": "Rooftop addition: {said}; ask whether it is a rooftop addition",
    },
    "rooftop-said-above-top": {
        "zh-TW": "樓層「{floor}」比總樓層高",
        "en": "floor 「{floor}」 is above the top floor",
    },
    "rooftop-said-described": {
        "zh-TW": "描述提到「{words}」",
        "en": "the description mentions 「{words}」",
    },
    "balcony-zero": {
        "zh-TW": "陽台：網站寫 0 個陽台，可能是沒填，要確認",
        "en": "Balcony: the site says 0 balconies, which may mean the field was left empty; check",
    },
    "layout-mismatch": {
        "zh-TW": "格局：描述寫「{stated}」，但網站寫 {rooms} 房間，要確認",
        "en": "Layout: the description says 「{stated}」 but the site lists {rooms} rooms; check",
    },
    # --- tenancy ---
    "occupied-until": {
        "zh-TW": "入住：目前有房客，{available} 租約到期後才能入住",
        "en": "Move-in: currently let; available after the lease ends on {available}",
    },
    "pet-surcharge": {
        "zh-TW": "寵物：描述寫帶寵物入住要另加費用{amount}（「{words}」）",
        "en": "Pets: the description adds a surcharge for pets{amount} (「{words}」)",
    },
}


def note(key: str, **values) -> str:
    """The message `key` in config.json's locale, formatted with `values`."""
    return MESSAGES[key][locale()].format(**values)
