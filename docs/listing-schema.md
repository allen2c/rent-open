# Listing schema

Every source is normalized into the same JSON shape, so criteria, the commute
estimate, duplicate grouping and the frontend never need to know which site a
listing came from.

## Where listings live

All paths are under the instance directory (`RENT_OPEN_INSTANCE_DIR`, default the
repo root). Everything under `data/` is generated and gitignored: listings carry
landlord and agent phone numbers, and photos may show people.

| Path | Content |
| --- | --- |
| `data/listings/<source>/<sourceListingId>.json` | one normalized listing per file; a rebuild rewrites only that file |
| `data/raw/listing-pages/<source>/<sourceListingId>.json` | the raw page or API response, kept so a parser fix can rebuild without refetching |
| `data/raw/listing-pages/<source>/latest-list.json` | the latest search-result snapshot; ids missing from it become `removed` |
| `data/listing-photos/<listing id>/<NN>.jpg` | downloaded photos (`NN` = display order) |

A listing id is `<source>-<sourceListingId>`, e.g. `rent-591-12345678`. Source ids are
spelled out (`rent-591`, `chinatrust-housing`, `site-visit`).

## Tri-state fields

Facts such as "has an elevator" are `true` / `false` / `null`. `null` means the
listing does not say, which is not the same as "no": criteria treat `false` as a
fail and `null` as "needs checking" (see [criteria.md](criteria.md)). A source
must only set `false` when the site actually says so.

## Fields

| Group | Fields | Notes |
| --- | --- | --- |
| Identity | `id`, `source`, `sourceListingId`, `url`, `title`, `description`, `sourceTags[]` | `description` is cleaned plain text |
| Raw | `rawPath` | instance-relative path of the raw page |
| Tracking | `firstSeenAt`, `lastSeenAt`, `listingStatus` | `active` / `removed`; `firstSeenAt` survives rebuilds |
| Location | `address`, `district`, `location {lat, lng}`, `locationPrecision`, `locationSource` | precision `exact` (house number), `street`, or `null`; source `<source>-position` (site's own pin) or `nominatim-address` (geocoded) |
| Price | `rentTwd`, `managementFeeTwd`, `managementFeeIncluded`, `parkingFeeTwd`, `totalMonthlyTwd`, `depositMonths` | `totalMonthlyTwd` = rent + management fee when not included |
| Kind | `unitKind`, `buildingType` | `whole-unit` / `independent-suite` / `shared-suite` / `room`; `elevator-building` / `mid-rise-with-elevator` / `walk-up-apartment` / `townhouse` |
| Floor | `floor`, `totalFloors` | basement floors are negative |
| Layout | `rooms`, `livingRooms`, `bathrooms`, `balconies`, `isDuplex` | `isDuplex` = 樓中樓 (two-level unit) or loft, tri-state |
| Area | `areaPing`, `areaKind`, `areaBreakdown` | 1 坪 (ping) ≈ 3.306 m²; see below |
| Amenities | `hasElevator`, `hasBalcony`, `hasKitchen`, `cookingAllowed`, `furniture[]`, `appliances[]` | tri-state |
| Exclusion flags | `isRooftopAddition`, `isBasement`, `isSheetMetalStructure`, `isIllegalPartition`, `isStorefront` | tri-state; 頂樓加蓋 (rooftop addition), 鐵皮 (sheet-metal structure), 隔間 (partitioned flat) |
| Use | `legalUse`, `nonResidentialUse` | `legalUse` is the site's 法定用途 text; `nonResidentialUse` is true for commercial / office / industrial use |
| Occupancy | `occupancyLimit` | `{maxPeople, gender}` or `null`; see below |
| Review | `describedRentTwd`, `reviewNotes[]` | a higher rent quoted in the description; one line per reason to call and ask |
| Photo judgments | `bedPlacement`, `jevPhotos`, `hasWindowAc`, `jevWindowAc` | see [jev.md](jev.md) |
| Text judgments | `jev` | answers, probabilities, request id and input hash of the text questions |
| Reference | `buildingAgeYears`, `facing`, `nearestTransit {name, meters}`, `petsAllowed`, `taxDeductible`, `householdRegistrationAllowed`, `parking`, `minimumLease`, `decoration` | for sorting and reading; not criteria |
| Poster | `posterKind`, `postedAt`, `updatedAt`, `contact {name, company, phone, line}` | `landlord` / `agent` / `management-company` / `other` |
| Photos | `photos[] {sourceUrl, localPath, capturedBy, caption?}` | `capturedBy`: `download`, `screenshot` or `site-visit` (own photos: `sourceUrl` is null, `caption` set) |
| Derived | `commute`, `criteria` | see below |
| Yours | `review {status, notes, rating}` | starts as `{"status": "new", "notes": "", "rating": null}` and is carried over on every rebuild |

### Area

Sites state area differently and nothing is converted: `areaPing` is the number
the listing gives. `areaKind` says which kind it is: `registered` (權狀, includes
shared building space, typical for agencies), `listed-usable` (the usable area a
rental site shows) or `indoor`. When an agency gives a breakdown it goes in
`areaBreakdown`: `mainBuildingPing`, `accessoryBuildingPing`, `commonAreaPing`,
`indoorPing`, `rentedPing`, `buildingPingExcludingCommon`. Duplicate matching
compares all of these (see [criteria.md](criteria.md#duplicate-posts)).

### Occupancy limit

`occupancyLimit` comes from keywords in the title or description such as 限女
(women only), 限男 (men only) or 限單身 / 限一人 (one person only):

```text
限單身 -> {"maxPeople": 1, "gender": null}
限女   -> {"maxPeople": null, "gender": "female"}
```

Whether it matters depends on `criteria.occupants` in `config.json`.

### Commute

Minutes by public transport from the listing to each person's destination, keyed
by the person `id` from `config.json` `people[]`:

```json
{"alex": 28, "sam": 41, "method": "r5-static-gtfs-grid", "approximate": true}
```

- A person's value is `null` when the grid has no route there.
- `method` is `r5-static-gtfs-grid` (offline r5py grid) or `google-grid-1km`
  (Google Routes grid); see [commute.md](commute.md).
- `approximate: true` when the location is less precise than a street, or was
  geocoded from the address rather than pinned by the site.
- `commute` is `null` when the listing has no location at all.

### Criteria

```json
{"passes": false, "failed": ["total-monthly-price"], "unknown": ["balcony", "commute-sam"]}
```

`passes` is true only when both lists are empty. The names and rules are in
[criteria.md](criteria.md).

## Incomplete addresses

Agencies often hide the house number so competitors cannot take the listing.
The commute is still estimated from the grid, but marked `approximate`, and
criteria ask for a check when it is within 5 minutes of the limit. There is no
manual override: a rebuild derives the location from the raw page again, so a
real address learned by phone belongs in your own notes (or, for a flat you
visit, in a site visit; see [house-tour.md](house-tour.md)).
