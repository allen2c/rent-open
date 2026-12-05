# Configuration

Everything about *your* search lives in one instance directory:

```
<instance>/
  config.json   where, who, and what you are looking for (this page)
  .env          API keys and deploy secrets (template: .env.example)
  data/         everything generated: listings, photos, commute grids, bookmarks…
```

The instance is the repo root unless `RENT_OPEN_INSTANCE_DIR` points elsewhere.
Keeping it outside the repo (e.g. `~/rent-search/`) means `git pull` never
touches your data, and you can keep several searches side by side:

```sh
export RENT_OPEN_INSTANCE_DIR=~/rent-search
```

Every tool reads the same variable: the collector, the routing scripts, the
Node scripts, `npm run dev` and `docker compose`. Without a `config.json`
everything falls back to `config.example.json`, so a fresh clone runs.

`config.json`, `.env` and `data/` are gitignored. Never commit them: listings
carry landlords' and agents' phone numbers.

## config.json

Start from `config.example.json`. Fields, top to bottom:

### `locale`

`"en"` (the default) or `"zh-TW"`. Default language of the site (the visitor can switch;
the choice is remembered in the browser) and of the review notes the
collector writes into listings.

### `region`

| Field | Meaning |
| --- | --- |
| `city` | One Taiwanese city or county, written as the sites do: `臺北市`, `新北市`, `臺中市`… (`台` and `臺` both work). |
| `districts` | Districts (鄉鎮市區) of that city to search, e.g. `["大安區", "信義區"]`. Empty or missing: the whole city. Unknown names stop the collector with the list of valid ones. |
| `timezone` | IANA zone for commute arrival times, e.g. `Asia/Taipei`. |

Sources that do not cover your city are skipped; see
[collecting-listings.md](collecting-listings.md) for which source covers what.

### `map`

| Field | Meaning |
| --- | --- |
| `center`, `zoom` | Initial map view and the "home" button. |
| `commuteGrid.bounds` | `south/north/west/east` of the commute grid. Cover every district you search plus a margin. |
| `commuteGrid.stepMeters` | Grid spacing for the Google grid (1000 is a good cost/accuracy trade-off). |
| `overlays.busRoutePrefixes` | TDX city codes whose city buses count for "bus hubs" (`TPE`, `NWT`, `TXG`, `KHH`, `TNN`, `TAO`…). |
| `overlays.busHubBounds` | Optional smaller box for bus hubs; defaults to the grid bounds. |
| `overlays.landmarks` | `[{ "label", "osmNames": [...] }]`: landmarks to find in OpenStreetMap by name. |

Grid cost grows with the area: a 12 km × 11 km box at 1 km is ~150 points ×
people. See [commute.md](commute.md).

### `people`

One entry per person who commutes. Any number works; two or three is typical.

```json
{ "id": "alex", "name": "Alex",
  "destination": { "label": "Alex's office", "address": "…", "location": { "lat": 25.03, "lng": 121.56 } } }
```

- `id` is the key of that person's minutes everywhere (`listing.commute.alex`,
  grid points, filters). Lowercase, no spaces. Changing it later means
  rebuilding the commute grid.
- `destination` is where they commute to (office, school). `location` is
  required for commute grids; `npm run geocode-places` fills it in from
  `address` (Google Geocoding), or copy it from any map.

### `places`

Extra markers on the map (where you live now, a gym…):
`[{ "id", "label", "address", "location" }]`. They get exact commute minutes
in the grid file but do not affect listings.

### `commute`

`arrival.weekday` (`Monday`…`Sunday`) and `arrival.time` (`HH:MM`, local
time in `region.timezone`): the Google grid asks for transit that arrives by
then on the next such day.

### `criteria`

What a listing must have to count as a match. Every field is optional:
leave it out or set it to `null`/`false` and it is not checked.

| Field | Check |
| --- | --- |
| `maxCommuteMinutesEachPerson` | Every person's transit time ≤ this. Within 5 minutes over: "needs checking", not a fail (grid estimates are rough). |
| `acceptedUnitKinds` | Any of `whole-unit`, `independent-suite`, `shared-suite`, `room`. |
| `requireElevator`, `requireBalcony`, `requireKitchen` | The listing must say so. |
| `requireSeparateBedroom` | The bed is not visible from the front door (judged from photos by Jev; see [jev.md](jev.md)). |
| `rejectWindowAirConditioner` | Fail when Jev is confident a photo shows a window-type AC. |
| `maxMonthlyTotalTwd` | Rent + management fee + parking (if bundled), per month. Also narrows the sites' own searches. |
| `minAreaPing`, `minAreaPingDuplex` | Minimum area in 坪 (ping, 3.3 m²); duplexes (樓中樓) may be smaller. |
| `excludeBuildingTypes` | Any of `rooftop-addition`, `basement`, `sheet-metal-illegal-structure`, `illegal-partition`, `storefront`. |
| `occupants` | `{ "count": 2, "genders": ["female", "male"] }`: listings limited to one person or one gender that you don't fit become "needs checking". |

How the three outcomes (match / needs checking / no match) are decided:
[criteria.md](criteria.md).

### `watchAreas`

Areas whose listings the Listings tab always shows, even when they fail the
criteria, to see the going rate there:

```json
{ "name": "Near Daan station", "radiusMeters": 800,
  "stations": [{ "name": "Daan", "lat": 25.0329, "lng": 121.5434 }] }
```

### `sources`

`{ "enabled": "all" }` or a list of source ids, e.g.
`{ "enabled": ["rent-591", "sinyi"] }`.

## After changing config.json

| You changed | Run |
| --- | --- |
| `criteria`, `occupants`, `locale` | `npm run rebuild-listings` (re-judges every listing without fetching) |
| `region` | `npm run collect-daily` |
| `people`, `map.commuteGrid` | rebuild the commute grid ([commute.md](commute.md)), then `npm run rebuild-listings` |
| `map.center`, `watchAreas`, `places` labels | nothing: reload the page |
