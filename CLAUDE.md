# abq-inspections

Archives the City of Albuquerque's weekly restaurant inspection PDF, parses
it, geocodes it, and publishes a static site: a searchable list and
map (one dot per restaurant) of every inspected restaurant, per-restaurant inspection
histories, CSV/SQLite downloads, and an Atom feed of closures. The City
overwrites the PDF at a fixed URL every week and keeps no history, so this
project's `archive/` is the only copy of past reports.

## Status

**Live since 2026-12-21** at https://treysu.github.io/abq-inspections/
(public repo `treysu/abq-inspections`, Pages deployed by GitHub Actions).
The daily workflow fetches the City's PDF, commits new reports, rebuilds and
deploys, so no local fetching is needed. Linked from the Vibe index at
https://treysu.github.io/vibe/ (card in the `treysu.github.io` repo).

## Architecture in one paragraph

`archive/` (PDFs + `manifest.csv`) is the source of truth and is committed.
`python -m abq_inspections.build` parses every archived PDF into a fresh
SQLite DB (`build/inspections.sqlite`) and writes the deployable site to
`dist/`: static files from `site/`, `data/index.json` + `data/places/*.json`
+ `data/latest.json`, `downloads/`, `feed.xml`, and the archived PDFs the
data links to. `dist/`, `build/` and the DB are gitignored build outputs.
A PDF that fails parse validation is skipped (and reported), never
published half-parsed. Details and reasoning: `NOTES.md`.

## How to run

This machine has more than one Python on PATH, and only the one `python`
resolves to (`C:\Python314`) has this project's dependencies. Use
`python -m pytest`, never bare `pytest` (that's a Python 3.12 without
pdfplumber).

```
python -m pip install -r requirements.txt

python -m abq_inspections.fetch               # archive the City's PDF if it's new
python -m abq_inspections.build               # rebuild DB + dist/ (~2.5 min cold, ~3 s cached)
python -m abq_inspections.build --site-only   # just recopy site/ after front-end edits
python -m abq_inspections.serve               # preview at http://localhost:8000/
python -m abq_inspections.serve --lan         # ...reachable from a phone on the LAN
python -m abq_inspections.stale               # exit 1 if no new report in 14 days
python -m abq_inspections.geocode --recheck   # re-geocode cached addresses the quadrant rules reject

python -m pytest                              # ~2 min (parses real PDFs)
# Browser checks (after a build); no package.json, borrow another project's Playwright:
PLAYWRIGHT_MODULE=C:/workspace/dev/active/meal-planner/node_modules/playwright node tests/e2e/site.e2e.js

# Inspect one PDF's parse (CSV/JSON for manual review):
python -m abq_inspections.parse archive/2026-09-13_v1.pdf --csv-out /tmp/export.csv --json-out /tmp/report.json
```

Environment variables: `ABQ_SITE_URL` (absolute site URL, used in
`feed.xml` and `og:image`; CI sets it from Pages), `ABQ_CONTACT` (optional
contact for the fetch User-Agent; never hard-code one, the repo is public).

## Layout

| Path | What |
|---|---|
| `abq_inspections/` | `fetch`, `parse`, `geocode`, `db`, `export` (DB to site data), `feed`, `build`, `serve`, `stale`, `archive` |
| `site/` | Front-end source: `index.html`, `app.js`, `style.css`, `about.html`, `404.html`, icons. Vanilla JS, Leaflet from cdnjs with SRI, no build step. |
| `archive/` | Weekly PDFs (`<week>_v<n>.pdf`), `manifest.csv`, `backfill/` (recovered past weeks), `unparsable/` (pre-Oct-2025 format, not used) |
| `data/` | `geocode_cache.csv` (committed so builds don't re-query the Census API), `geocode_overrides.csv` (manual coordinates) |
| `.github/workflows/update.yml` | Daily fetch, then archive/commit/build/deploy; tests and deploy on push |

## Repo destination

Public GitHub repo with GitHub Pages (free), decided 2026-12-08, launched
2026-12-21. Everything committed here is public.

- Commit with the GitHub noreply address
  (`43558805+treysu@users.noreply.github.com`, set in this repo's local git
  config). History was rewritten on 2026-12-21 to replace the personal email
  on the first 9 commits; keep personal addresses out of commits and files.
- The bot commits new PDFs to `main` daily, so `git pull` before working
  locally.
- Pushing this repo over HTTPS can fail with "remote end hung up" (pack is
  ~20 MB); use `git -c http.postBuffer=524288000 push`.
- Optional: Settings → Variables → `ABQ_CONTACT`; custom domain under
  Pages (CNAME record at the registrar, then enforce HTTPS).
