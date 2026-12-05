# rent-open

A rental-flat search tool for Taiwan: it collects listings from ten Taiwanese
rental sites, judges each one against your own criteria, and shows them on a
map coloured by how long each person in your household would commute.

- **Commute map**: transit minutes from every point of the city to each
  person's office or school, as contour bands; switch between people or show
  the worst of all.
- **Listings**: one list across all sources, with the same flat posted on
  several sites grouped together, filters and sorting, cards on the map, a
  detail view with photos, and what still needs asking.
- **Criteria**: commute limit, budget, area, unit kind, elevator, balcony,
  kitchen, separate bedroom, building types to avoid, occupancy limits — each
  optional. Every listing comes out as *match*, *needs checking* or *no match*.
- **Bookmarks**: categories and notes, shared live between everyone who has
  the page open.
- **Floor plan and 3D tour** for flats you visit in person.
- **English and Traditional Chinese UI**.

Everything specific to one search — city, districts, people, destinations,
criteria — is in one `config.json`. Nothing in the code is tied to a city.

## Quick start

Requirements: Node 22.18+ (runs the TypeScript scripts directly), Python 3.12+
with [uv](https://docs.astral.sh/uv/). Docker is optional.

```sh
git clone https://github.com/allen2c/rent-open.git && cd rent-open
npm install
cp config.example.json config.json      # then edit: city, districts, people, criteria
cp .env.example .env                    # optional keys: Google Maps, Jev
npm run collect-daily                   # fetch and judge listings (takes a while; resumable)
npm run dev                             # http://localhost:5173
```

The map needs a commute grid before it can colour anything: either the
Google Routes grid (`npm run build-commute-grid -- --max-elements 500`,
needs `GOOGLE_MAPS_API_KEY`, stays within the free tier) or the free offline
r5 grid. Both are explained in [docs/commute.md](docs/commute.md).

Keep your search outside the repo if you like: set
`RENT_OPEN_INSTANCE_DIR=/absolute/path` and put `config.json`, `.env` and
`data/` there ([docs/configuration.md](docs/configuration.md)).

## Documentation

| Topic | Read |
| --- | --- |
| Every setting in `config.json` | [docs/configuration.md](docs/configuration.md) |
| Developing: layout, commands, tests, conventions | [docs/development.md](docs/development.md) |
| How data flows from sites to the page | [docs/architecture.md](docs/architecture.md) |
| Collecting listings; which source covers which city | [docs/collecting-listings.md](docs/collecting-listings.md) |
| Adding a rental site | [docs/adding-a-source.md](docs/adding-a-source.md) |
| Match / needs checking / no match; duplicates | [docs/criteria.md](docs/criteria.md) |
| Listing JSON fields | [docs/listing-schema.md](docs/listing-schema.md) |
| Jev: reading listing text and photos with an LLM | [docs/jev.md](docs/jev.md) |
| Commute grids and map layers | [docs/commute.md](docs/commute.md) |
| Site visits, floor plans and the 3D tour | [docs/house-tour.md](docs/house-tour.md) |
| Putting it online with a password | [docs/deployment.md](docs/deployment.md) |

## Be a good guest

The collector reads public listing pages only: at most one request per
second per site, robots.txt respected, no logins, no getting around bot
protection. Listings contain landlords' and agents' phone numbers, so
`data/` must never be committed or published; the production server keeps
everything behind a password.

## License

Apache 2.0, see [LICENSE](LICENSE).
