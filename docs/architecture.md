# Architecture

```
Taiwanese rental sites (10)      Google Routes / GTFS + OpenStreetMap
        │  collector/ (Python)            │  scripts/ (Node), routing/ (Python)
        ▼                                 ▼
<instance>/data/listings/*.json    <instance>/data/commute-grid*.json, map-overlays/
        │
        │  import.meta.glob: bundled into the page at build time
        ▼
src/ (Vite + TypeScript + Leaflet) ──/api/bookmarks (changes + SSE)──▶ data/bookmarks.json
```

There is no database: JSON files are the store, one file per listing. The
frontend imports them at build time, so the dev server shows new listings
after a reload and a production build is a static site plus a tiny API for
bookmarks.

## Folders

| Path | What |
| --- | --- |
| `config.example.json` | Settings template; your copy is `<instance>/config.json` ([configuration.md](configuration.md)) |
| `src/main.ts` | Map, commute contour bands (d3-contour), control panel, home button |
| `src/listing-data.ts` | Loads listings, criteria wording, status, cross-source grouping (no DOM) |
| `src/listings.ts` | List, map cards, detail view, filters, sorting, keyboard |
| `src/i18n/` | UI strings: `en` and `zh-TW` catalogs |
| `src/bookmarks.ts`, `src/lightbox.ts`, `src/overlays.ts`, `src/sheet.ts` | Bookmark store client, photo viewer, map layers, phone bottom sheet |
| `src/floor-plan.ts`, `src/house-tour*.ts` | Floor plan (SVG), walkable grid and paths; 3D tour (three.js, loaded on demand) |
| `vite.config.ts` | Resolves the instance dir, serves photos, mounts the bookmarks API on the dev server |
| `server/server.mjs` | Production server: login, static files, bookmarks API; no dependencies |
| `collector/rent_open_collector/` | Listing collector (uv project), see below |
| `collector/tests/` | pytest; `fixtures/` are raw responses with personal data scrubbed |
| `routing/` | Offline commute grid (r5py, Java 21), GTFS slimming, map layers |
| `scripts/` | Google commute grid, geocoding, spending ledger, deploy, photo calibration |
| `examples/` | A made-up site visit and floor plan to try the 3D tour |

### Collector modules

| Module | Role |
| --- | --- |
| `sources/<site>.py` | One per site: `fetch_list`, `fetch_details`, `normalize` |
| `taiwan_regions.py` | Cities, districts and postal codes; validates `region` |
| `pipeline.py` | Shared steps after fetching: `build` and `download_photos` |
| `jev_text.py`, `jev_photos.py` | LLM questions on listing text and photos (optional) |
| `listing_rules.py` | Text rules: storefronts, no cooking, office use, occupancy limits… |
| `geocode.py` | Address → coordinates (OSM Nominatim, cached, 1 request/s) |
| `commute.py` | Commute minutes for a coordinate, interpolated from the grid |
| `criteria.py` | The judgement: match / needs checking / no match |
| `duplicates.py` | Same flat on several sites |
| `daily.py`, `collect.py` | The daily run; per-source CLI |
| `site_visit.py` | Turns hand-written site visits into listings |

## A listing's life

1. `sources/<site>.fetch_list` then `fetch_details`: list and detail pages,
   saved raw under `data/raw/listing-pages/<site>/`.
2. `pipeline.build`: the source's `normalize` maps only what the site states;
   `pipeline.finish` adds the shared parts — Jev reads the text, shared-flat
   and exclusion flags, text rules, coordinates (Nominatim when the site has
   none), commute minutes, Jev on downloaded photos, then `criteria.evaluate`.
3. `pipeline.download_photos`.
4. `daily.py` runs 1–3 for every enabled source, builds again after photos
   (photo questions need them), and writes a change report including new
   cross-source duplicates.
5. The page groups listings across sources (`src/listing-data.ts`), decides
   each group's status and renders it (`src/listings.ts`).

## External services and cost

| Service | For | Cost control |
| --- | --- | --- |
| Rental sites | Listings | ≤ 1 request/s per site, raw pages cached, details fetched once |
| Jev (TypeSafe) | Text and photo questions | Cached by input hash / photo path; only changed inputs are asked; optional |
| OSM Nominatim | Addresses without coordinates | 1 request/s, cached forever |
| Google Routes / Geocoding | Commute grid, destinations | Monthly ledger and hard caps; optional (r5 is free) |
