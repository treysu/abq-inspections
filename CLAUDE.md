# abq-inspections

Watches the City of Albuquerque's weekly restaurant inspection PDF, parses
it into structured data, geocodes it, and shows it on a Leaflet map with a
future weekly email digest. Source PDF is at a fixed URL and gets
overwritten weekly with no history kept by the city, so this project's
`/archive/` is the only copy of past reports.

## Status

Phases 1 (fetch/archive), 2 (parser), 3 (geocoding), and 4 (map) are done.
Phase 5's workflow file (`.github/workflows/update.yml`) is written but
**not yet live** — this project has no GitHub remote yet (deliberately,
per your choice to hold off). See "Repo destination" below for what has
to happen before it can actually run.

## How to run

This machine has more than one Python install on PATH, and only the one
`python` resolves to (`C:\Python314`) has this project's dependencies.
Always invoke pytest as `python -m pytest`, not bare `pytest` — a bare
`pytest` on this machine resolves to a *different* Python (3.12, under
`AppData\Local\Programs\Python\Python312`) that doesn't have pdfplumber
installed and will fail with `ModuleNotFoundError`.

```
python -m pip install -r requirements.txt

# Download the current week's PDF if it's changed since last fetch:
python -m abq_inspections.fetch

# Parse a PDF into structured records + CSV/JSON export for manual review:
python -m abq_inspections.parse archive/2026-09-13_v1.pdf --csv-out /tmp/export.csv --json-out /tmp/report.json

# Geocode a report's establishment addresses (cached in data/geocode_cache.csv):
python -m abq_inspections.geocode archive/2026-09-13_v1.pdf

# Ingest a report into the DB and export site/data/*.geojson + latest.json
# (refuses to publish if parse validation found any problems):
python -m abq_inspections.export archive/2026-09-13_v1.pdf

# Then open the map (must be served over HTTP — fetch() of the geojson
# fails on a file:// URL). Serve from the project root, not site/, so the
# popups' "View inspection report" links (../archive/...) resolve:
python -m http.server 8000
# -> http://localhost:8000/site/

# Run tests:
python -m pytest
```

## Repo destination

Local-only for now, by choice — Phase 5 needs a GitHub remote (for Actions
+ Pages) and you asked to hold off on creating one. When you're ready:

1. Create the GitHub repo (public, if using free Pages hosting) and push
   this project to it.
2. In the repo's Settings → Pages, set **Source: GitHub Actions** (a
   one-time manual setting; the workflow can't do this part itself).
3. No secrets to configure — `update.yml` only uses the automatically
   provided `GITHUB_TOKEN`, nothing external.
4. Trigger the workflow once via **Actions → Update inspection data → Run
   workflow** to confirm it fetches, commits, and deploys Pages
   end-to-end. I haven't been able to test the workflow file itself
   end-to-end (no `act` or `gh` available in this environment, and it
   needs live GitHub infra either way) — the fetch/parse/geocode/export
   steps it calls are all tested, but the YAML orchestration (issue
   creation on failure, commit-only-if-changed, Pages deploy) is untested
   until it runs for real.

## Design notes

See `NOTES.md` for parsing decisions made where the original handoff spec
was ambiguous or the fixture PDF didn't match its examples exactly.
