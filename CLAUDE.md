# abq-inspections

Archives the City of Albuquerque's weekly restaurant inspection PDF, parses
it, geocodes it, and publishes a static site: a searchable list and
clustered map of every inspected restaurant, per-restaurant inspection
histories, CSV/SQLite downloads, and an Atom feed of closures. The City
overwrites the PDF at a fixed URL every week and keeps no history, so this
project's `archive/` is the only copy of past reports.

## Status

Built and tested locally, **not yet launched**. The site, the rebuild
pipeline and the GitHub Actions workflow are done (see `HANDOFF.md`). What's
left is the launch: create the GitHub repo, push, turn on Pages, and run
the workflow once.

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

python -m pytest                              # ~2 min (parses real PDFs)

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
| `site/` | Front-end source: `index.html`, `app.js`, `style.css`, `about.html`, `404.html`, icons. Vanilla JS, Leaflet + markercluster from cdnjs with SRI, no build step. |
| `archive/` | Weekly PDFs (`<week>_v<n>.pdf`), `manifest.csv`, `backfill/` (recovered past weeks), `unparsable/` (pre-Oct-2025 format, not used) |
| `data/` | `geocode_cache.csv` (committed so builds don't re-query the Census API), `geocode_overrides.csv` (manual coordinates) |
| `.github/workflows/update.yml` | Daily fetch, then archive/commit/build/deploy; tests and deploy on push |

## Repo destination

Public GitHub repo with GitHub Pages (free), decided 2026-12-08. Launch
steps:

1. Create the public repo and push `main`. The local history was started
   fresh on 2026-12-08 so the old hard-coded contact email is in no
   commit. Keep it that way.
2. Repo Settings → Pages → **Source: GitHub Actions**.
3. Optional: Settings → Variables → `ABQ_CONTACT`; custom domain under
   Pages (CNAME record at the registrar, then enforce HTTPS).
4. Actions → "Update inspection data" → Run workflow, and watch it
   end-to-end (tests, fetch, build, deploy). It has never run on real
   GitHub infrastructure yet.
5. Delete the pre-launch Windows scheduled task if one was set up, and
   commit any PDFs it archived *before* the first push.
