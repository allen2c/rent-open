"""Copy a raw listing page into tests/fixtures/<source>/ with personal data removed.

Raw pages hold landlord and agent names, phones and LINE ids, which must never
be committed. This replaces contact blocks with placeholders and masks anything
that looks like a phone number or LINE id in every string.

Reads the raw page from the instance in $RENT_OPEN_INSTANCE_DIR (default: the repo).

Usage (from collector/):
  RENT_OPEN_INSTANCE_DIR=/path/to/instance uv run python tests/scrub_fixture.py rent-591 21558831
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INSTANCE_DIR = Path(os.environ.get("RENT_OPEN_INSTANCE_DIR") or ROOT).expanduser().resolve()
PHONE = re.compile(r"(?<![\d.])(?:\+?8869\d{8}|09\d{2}[\s-]?\d{3}[\s-]?\d{3}|(?:\+?886[\s-]?|\(?0\d{1,2}\)?[\s-]?)\d{3,4}[\s-]?\d{4})(?![\d.])")
PERSON = re.compile(r"[\u4e00-\u9fff]{1,2}(小姐|先生|太太|女士)")
LINE_ID = re.compile(r"(?i)(?<![\w-])(line\s*(?:id)?\s*[:：]\s*)[@\w.\-]+")
# broker / agent licence numbers, e.g. (113) 登字第016675號, 營業員證號
LICENCE = re.compile(r"(?:\(\d{2,3}\)\s*)?[\u4e00-\u9fff]{0,4}字第\s*\d+\s*號|(?<=證號[:：])\s*[\w()（）-]+")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# agent name right after a label in stored HTML, e.g. 信義 <span>經紀人員</span><span>NAME</span>
LABELLED_NAME = re.compile(r"((?:經紀人員|營業員|聯絡人|聯絡房東)\s*(?:</[^>]+>\s*<[^>]+>|[(（:：]\s*))[^<)）]{1,12}")
PERSONAL_KEYS = {"linkman", "role_name", "mobile", "phone", "tel", "line", "name", "imName", "avatar", "nick_name",
                 "certificateTxt", "email", "uid", "user_id", "brokerID", "lineInviteUrl", "lineQRCode", "picUrl",
                 "license_number", "line_id", "photo", "number"}
# keys that are personal wherever they appear
ALWAYS_PERSONAL = {"linkman", "role_name", "mobile", "nick_name", "posterName", "contactPerson", "ContactPerson",
                   "license_number", "line_id"}
CONTACT_BLOCKS = {"linkInfo", "contact", "agent", "agent_details", "broker", "brokerCard"}


def scrub(value, key: str = "", inside_contact: bool = False):
    if isinstance(value, dict):
        return {k: scrub(v, k, inside_contact or k in CONTACT_BLOCKS) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, key, inside_contact) for v in value]
    if isinstance(value, str):
        lowered = key.lower()
        if (inside_contact and key in PERSONAL_KEYS) or key in ALWAYS_PERSONAL or "email" in lowered or lowered.startswith("employee_"):
            return "" if not value else "（已移除）"
        value = LICENCE.sub("（證號已移除）", EMAIL.sub("someone@example.com", PHONE.sub("0900-000-000", value)))
        value = LABELLED_NAME.sub(r"\1（已移除）", LINE_ID.sub(r"\1（已移除）", value))
        return PERSON.sub(r"某\1", value)
    return value


def main() -> None:
    source, listing_id = sys.argv[1], sys.argv[2]
    raw = json.loads((INSTANCE_DIR / "data" / "raw" / "listing-pages" / source / f"{listing_id}.json").read_text())
    target = Path(__file__).parent / "fixtures" / source / f"{listing_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(scrub(raw), ensure_ascii=False, indent=1) + "\n")
    print(f"wrote {target.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
