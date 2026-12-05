"""Shared paths, polite HTTP, and JSON helpers."""

from __future__ import annotations

import json
import os
import threading
import time
from functools import cache
from pathlib import Path
from typing import Any

import httpx

from . import taiwan_regions

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# One instance = config.json + .env + data/. Defaults to the repo itself; point
# RENT_OPEN_INSTANCE_DIR elsewhere to keep a private search outside the repo.
INSTANCE_DIR = Path(os.environ.get("RENT_OPEN_INSTANCE_DIR") or PROJECT_ROOT).expanduser().resolve()
DATA = INSTANCE_DIR / "data"
LISTINGS_DIR = DATA / "listings"
RAW_PAGES_DIR = DATA / "raw" / "listing-pages"
PHOTOS_DIR = DATA / "listing-photos"


def config_path() -> Path:
    """INSTANCE_DIR/config.json, or the repo's config.example.json when there is none yet."""
    own = INSTANCE_DIR / "config.json"
    return own if own.exists() else PROJECT_ROOT / "config.example.json"


@cache
def config() -> dict:
    """The search settings (see docs/configuration.md)."""
    return json.loads(config_path().read_text())


def criteria() -> dict:
    return config()["criteria"]


def people() -> list[dict]:
    return config()["people"]


def person_ids() -> list[str]:
    return [person["id"] for person in people()]


def city() -> str:
    """The searched city or county, normalized to 臺 (e.g. 臺北市, 新北市)."""
    return region()[0]


def normalize_city(name: str) -> str:
    return name.replace("台", "臺")


@cache
def region() -> tuple[str, tuple[str, ...]]:
    """(city, districts) from config.json region, checked against the Taiwan regions table.

    An empty or missing districts list means every district of the city.
    """
    settings = config()["region"]
    name = taiwan_regions.normalize(settings["city"])
    wanted = [taiwan_regions.normalize(d) for d in settings.get("districts") or []]
    try:
        taiwan_regions.validate(name, wanted)
    except ValueError as error:
        raise SystemExit(f"{config_path()}: region: {error}") from None
    return name, tuple(wanted or taiwan_regions.districts(name))


LOCALES = ("en", "zh-TW")


def locale() -> str:
    """Language of the notes the collector writes into listings (config.json locale)."""
    value = config().get("locale") or "en"
    if value not in LOCALES:
        raise SystemExit(f"{config_path()}: locale {value!r} is not one of {', '.join(LOCALES)}")
    return value


def max_monthly_total() -> int:
    return int(criteria()["maxMonthlyTotalTwd"])


def raw_dir(source: str) -> Path:
    """data/raw/listing-pages/<source>/: one raw JSON per listing plus latest-list.json."""
    return RAW_PAGES_DIR / source


def out_dir(source: str) -> Path:
    """data/listings/<source>/: one normalized listing JSON per listing."""
    return LISTINGS_DIR / source


def list_snapshot(source: str) -> Path:
    return raw_dir(source) / "latest-list.json"


def search_districts() -> list[str]:
    """Districts every source searches (config.json region.districts, 臺 spelling)."""
    return list(region()[1])

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0 Safari/537.36"
)


def load_env() -> None:
    """Load INSTANCE_DIR/.env into os.environ (without overriding)."""
    env_path = INSTANCE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class PoliteClient:
    """httpx client that waits at least `min_interval` seconds between requests."""

    def __init__(self, min_interval: float = 1.0, referer: str | None = None):
        headers = {"User-Agent": USER_AGENT, "Accept-Language": "zh-TW,zh;q=0.9"}
        if referer:
            headers["Referer"] = referer
        self.client = httpx.Client(headers=headers, timeout=30, follow_redirects=True)
        self.min_interval = min_interval
        self._last = 0.0
        self._lock = threading.Lock()

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Paced request with retry and backoff on transport errors, 429 and 5xx."""
        for attempt in range(4):
            with self._lock:
                wait = self.min_interval - (time.monotonic() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            try:
                response = self.client.request(method, url, **kwargs)
            except httpx.TransportError:
                if attempt == 3:
                    raise
                time.sleep(5 * (attempt + 1))
                continue
            if response.status_code in (429, 502, 503, 504) and attempt < 3:
                time.sleep(10 * (attempt + 1))
                continue
            return response
        raise RuntimeError("unreachable")

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text())


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")
