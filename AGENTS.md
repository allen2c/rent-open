# AGENTS.md

rent-open: a Taiwan rental search tool (commute map + listings from 10 sites,
judged against configurable criteria). Vite/TypeScript frontend, Python
collector, JSON files as the database. Start with [README.md](README.md), then
[docs/development.md](docs/development.md).

## Rules for every change

- English for code, comments, commit messages and docs. UI strings go in both
  `src/i18n/en.ts` and `src/i18n/zh-TW.ts`, never inline.
- Nothing about one particular search goes in the code: cities, districts,
  people, places and thresholds come from `config.json`
  ([docs/configuration.md](docs/configuration.md)). Code that needs a new
  setting gets a new config field, documented, with a default that keeps old
  configs working.
- This repo is public. Never commit `config.json`, `.env`, `data/`, real
  listings, phone numbers, names, or addresses of anyone's home or office.
  Test fixtures must go through `collector/tests/scrub_fixture.py` and be
  grepped for phone numbers, LINE ids and names before they are added.
- Be polite to the rental sites: at most 1 request per second per site,
  respect robots.txt, no logged-in sources, no WAF or Cloudflare bypassing.
- Google Maps APIs cost money: use the caches and ledger, fetch only what is
  missing, always pass `--max-elements`.
- Long jobs run in resumable chunks of under 10 minutes.
- Frontend changes are checked at phone sizes (393×570 and 375×540) as well as
  desktop, in both languages, against a sandbox bookmarks file
  (`RENT_OPEN_BOOKMARKS_PATH`).

## Checks before committing

```sh
npm run build                  # tsc (no unused variables) + bundle
npm run test-server            # production server tests
cd collector && uv run pytest  # collector tests (no network)
```

After changing `criteria.py`, `listing_rules.py`, `jev_text.py` or
`jev_photos.py`, run `npm run rebuild-listings` so the page sees the new
judgement. When the wording of a photo question changes, bump that question's
version constant (`QUESTION_VERSION`, `WINDOW_AC_QUESTION_VERSION`) or the
cache will not ask again.
