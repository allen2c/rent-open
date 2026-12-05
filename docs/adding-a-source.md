# Adding a rental site

A source is one module in `collector/rent_open_collector/sources/` that fetches
a site's search results and detail pages and turns each raw page into a *draft*
listing. The rest (Jev, text rules, geocoding, commute, criteria) is shared in
`pipeline.py`.

## Supported cities

Every source declares `SUPPORTED_CITIES` (臺 spelling, e.g. `{"臺北市", "新北市"}`)
and `LIVE_VERIFIED_CITIES` (the ones you actually ran against the site). Read
the city with `common.city()` and districts with `common.search_districts()`;
never write a city name into the code. When the site has its own city or
district ids, take them from the site's own lookup script or menu, save them
as `sources/<source>_regions.json`, and add the table to the coverage test in
`tests/test_taiwan_regions.py`. Postal codes and the official district list
are in `taiwan_regions.py`; `taiwan_regions.split_address` and `district_of`
parse 「臺北市大安區…」 style addresses. Current coverage:
[collecting-listings.md](collecting-listings.md#sources-and-cities).

## Module interface

| Name | Purpose |
| --- | --- |
| `SOURCE` | id used in listing ids and paths, spelled out: `chinatrust-housing`, not `cth` |
| `NAME` | display name |
| `PHOTO_HEADERS` | optional extra headers for photo downloads (e.g. a `Referer`) |
| `fetch_list() -> dict[str, dict]` | fetch every search-result page; write `latest-list.json` with `{"fetchedAt", "items": {id: entry}}`; return the items |
| `fetch_details(max_details, refresh_hours) -> int` | fetch detail pages that are new, changed in the list, or older than `refresh_hours` into `raw_dir(SOURCE)/<id>.json`, at most `max_details` this run; return how many are still pending |
| `normalize(raw) -> dict` | raw page → draft listing |

Register the module in `SOURCES` in `sources/__init__.py`; the daily run and
`collect all-sources` go through that list in order. The frontend also needs a
display name for the new source id (`src/listing-data.ts`).

`rent_591.py` is a compact example of a JSON API source; `nuxt.py` decodes
`__NUXT_DATA__` for Nuxt-based sites.

### Search scope

Search only the districts from `common.search_districts()` (config
`region.districts`) and prices up to `common.max_monthly_total()`, filtering on
the site's side when it can.

### The draft

`normalize` returns the listing fields of [listing-schema.md](listing-schema.md)
that the site states, plus two working keys that `pipeline.finish` removes:

- `jevInputs`: `{"layout": str, "floor": str}`, the site's raw layout and floor
  text for Jev;
- `photoUrls`: photo URLs in display order.

Also set `id`, `source`, `sourceListingId`, `url`, `rawPath`, `listingStatus`
and a plain-text `description` (`jev_text.clean_text`).

Rules learned the hard way:

- **Do not guess.** A missing fact is `null` and becomes "needs checking"; a
  wrong guess hides or wrongly fails a flat. But when the site clearly says no
  (no cooking, no elevator, a walk-up building) set `false`.
- Form defaults ("0 bathrooms", "age 0 years", "fee $0") mean "not filled in".
- Say which area it is in `areaKind` (`registered` 權狀 area for most agencies,
  `listed-usable`), and fill `areaBreakdown` (`indoorPing`, …) when the site
  breaks it down: duplicate matching across sites depends on it.
- Put the site's legal-use text in `legalUse` as is; the shared rules flag
  non-residential use.
- To say "ask about partitioning" (e.g. an added room), set
  `isIllegalPartition: None` explicitly. Leaving the key out lets the pipeline
  apply its default (`false` for a whole unit). Same for `isSheetMetalStructure`.
- Check the site's coordinates: if one pin is shared by different addresses,
  drop it and let the address be geocoded (`locationSource` then becomes
  `nominatim-address`).
- Only listing pages go in `raw_dir(SOURCE)`: the pipeline treats every JSON
  there except `latest-list.json` as a listing. Use
  `source_helpers.UnavailableListings` (stored in `data/cache/`) to remember
  removed pages for 7 days instead of refetching them.

### Shared helpers

- `common.PoliteClient(min_interval=1.0, referer=...)`: paced `get`/`post` that
  retry with backoff on transport errors, 429 and 5xx. Use it for every request.
- `common`: `raw_dir`, `list_snapshot`, `read_json`, `write_json`, `log`, `now_iso`.
- `listing_rules`: `number`, `parse_floor`, `parse_layout`, `deposit_months`,
  `BUILDING_TYPES`.
- `sources/source_helpers.py`: `html_text`, `UnavailableListings`.

Log progress with an ETA; keep a default `--max-details` run under ten minutes.

## Politeness

- At most **1 request per second per site** (`PoliteClient` default; never
  lower `min_interval`, never parallelize requests to one site).
- Obey the site's `robots.txt`; note what it says in the module docstring.
- No bypassing WAFs, Cloudflare challenges or other bot protection: if a site
  blocks plain requests, leave it out.
- No sources that need a login (social networks, member-only pages).

## Fixtures and tests

Raw pages contain landlord and agent names, phone numbers and LINE ids, so
fixtures are always scrubbed:

```sh
cd collector
uv run python tests/scrub_fixture.py <source id> <listing id>   # writes tests/fixtures/<source id>/<listing id>.json
grep -nE '09[0-9]{2}|line|@|先生|小姐' tests/fixtures/<source id>/*.json      # then check by eye
```

`scrub_fixture.py` blanks contact blocks and masks phone numbers, LINE ids,
emails, licence numbers and labelled names. If a new site's contact fields slip
through, extend the script instead of hand-editing the fixture. Check addresses
for private house numbers too.

Add `tests/test_<module>.py` with 2–3 fixtures (like `tests/test_rent_591.py`):
`normalize` fields for a regular flat and the awkward cases, and
`pipeline.finish(draft, raw, previous, client=None)` with
`pipeline.geocode.locate` monkeypatched so tests stay offline. Then
`cd collector && uv run pytest -q`.

## Done when

1. List and details run in resumable batches at ≤ 1 request/s, within robots.txt.
2. Output follows the schema; tri-state fields are not guessed.
3. Listings have coordinates (from the site or geocoded) and photos, or the
   module docstring says why not.
4. Five listings compared field by field with the site; a flat posted on
   another source groups with it ([criteria.md](criteria.md#duplicate-posts)).
5. Registered in `SOURCES` and part of the daily run.
