# Handoff: ABQ Restaurant Inspection Map

Status snapshot for picking this project back up. For day-to-day
reference see `CLAUDE.md` (what/how-to-run) and `NOTES.md` (every
non-obvious design decision, with reasoning). This file is about *where
things stand and what's next*. It goes stale faster than those two, so
trust them if they ever disagree.

## Where things stand (2026-12-08)

| Area | Status |
|---|---|
| Fetch & archive | Done. Dedupes against every archived PDF by hash, records each fetch in `archive/manifest.csv`. No DB involved. |
| Parser | Done. 17 weekly reports (Oct 2025 to Nov 2026) parse cleanly; 2 backfill reports have source errors in the City's PDF and are skipped and reported. |
| Geocoding | Done. 476 of 489 establishments mapped; the other 13 are listed but not on the map. |
| Build | Done. `python -m abq_inspections.build` rebuilds DB + `dist/` from the archive. Output verified equal to the old accumulated DB (apart from 3 strings an older parser left trailing junk in). |
| Site | Done: search, sortable list, map with one dot per restaurant, detail timelines with source-PDF links, shareable URLs, near me, recent-closures panel, About page, downloads, Atom feed, light/dark theme switch, mobile layout. 51 headless-browser checks pass. |
| Automation | Written, **never run on GitHub**. Daily fetch → commit PDF → rebuild → deploy; tests + deploy on push; labeled issues for parse failures and for no new report in 14 days. |
| Launch | **Not done.** Needs a public GitHub repo and Pages enabled. Steps in `CLAUDE.md` → "Repo destination". |
| Email digest | Not started. The Atom feed works with a feed-to-email service if wanted later. |

Test suite: **95 passing** (`python -m pytest`, about 2 minutes).

## What's next

1. **Launch** (see `CLAUDE.md`). Decisions still open: which GitHub
   account/repo name, and whether to use a custom domain.
2. Until launch, something has to run `python -m abq_inspections.fetch` at
   least weekly or reports are lost. A Windows scheduled task was proposed;
   check whether one exists (`Get-ScheduledTask -TaskName "ABQ*"`).
3. After launch, consider: an email digest via the feed; a parser look at
   the 5 violations with an empty category (NOTES.md, "Site v2"); adding
   the pre-Oct-2025 format in `archive/unparsable/`.

## Known loose ends

- `5368 PAN AMERICAN FWY NE` (NO BULL PRIME MEATS LLC, and since then a few
  other addresses) can't be geocoded by the Census API. They're listed on
  the site as "not on map" and on the About page. Fix by hand in
  `data/geocode_overrides.csv` if wanted.
- Browser tests: `node tests/e2e/site.e2e.js` (after a build). There's no
  `package.json`; on this machine run it with
  `PLAYWRIGHT_MODULE=C:/workspace/dev/active/meal-planner/node_modules/playwright`.
  Screenshots land in `build/e2e-shots/`. Not run in CI.
