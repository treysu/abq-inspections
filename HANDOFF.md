# Handoff: ABQ Restaurant Inspection Map

Status snapshot for picking this project back up. For day-to-day
reference see `CLAUDE.md` (what/how-to-run) and `NOTES.md` (every
non-obvious parsing/design decision, with reasoning). This file is about
*where things stand and what's next* — it will go stale faster than those
two, so trust `CLAUDE.md`/`NOTES.md` over this if they ever disagree.

## Where things stand

| Phase | Status |
|---|---|
| 1. Fetch & archive | Done. `fetch.py` verified live against the real cabq.gov URL. |
| 2. Parser | Done. 55/55+ establishments parse; every §2d quirk has a test; 0 validation problems on the fixture. |
| 3. Geocoding | Done. 42/43 fixture addresses (97.7%) geocode inside the Albuquerque bounding box; 1 flagged, not guessed. |
| 4. Map | Done. Leaflet map in `site/`, verified in an actual headless Chrome session (not just unit tests) — filters, popups, mobile layout all confirmed working. |
| 5. Automation | **Workflow written, not deployed.** `.github/workflows/update.yml` exists and its logic has been dry-run piece by piece, but there is no GitHub remote yet and the workflow has never executed for real. |
| 6. Email digest | Not started. |
| 7. Backfill | Done for what's recoverable. 8 past weeks (Oct 2025 to Feb 2026) loaded into the DB from `archive/backfill/`, alongside the current week (9 weeks total). 2 more in `archive/backfill/` parse but aren't loaded: each has one source error in the city's PDF (NOTES.md "Format drift"). 14 pre-Oct-2025 reports kept in `archive/unparsable/` (different format, not processed). Provenance in each folder's `sources.csv`. |

Test suite: **81/81 passing** (`python -m pytest` — see the note below about
which `python`).

## What's blocking Phase 5 from going live

You chose to hold off on creating a GitHub repo rather than have me create
one. Nothing else is blocking it. When you're ready, `CLAUDE.md`'s "Repo
destination" section has the exact steps (create repo → push → set Pages
source to "GitHub Actions" in repo settings → manually trigger the
workflow once to confirm it end-to-end). That manual trigger will be the
*first real execution* of `update.yml` — it's untested beyond dry-running
the shell logic in a scratch repo, because there's no `act` or `gh` in
this environment to simulate GitHub Actions locally.

## What's next

1. **If you want to go live**: make the repo-destination decision above,
   push, flip on Pages, trigger the workflow, watch it either succeed or
   fail loudly (an issue gets opened on parse failure; a bad Actions
   version pin would just fail the step visibly — see NOTES.md's Phase 5
   section for the one specific thing to check first).
2. **Phase 6 (email digest)** needs a decision before I'd write code
   against it: which newsletter/email service (handoff doc suggested
   Buttondown as an example, but that's not a commitment). Also a
   reminder from the handoff doc's guardrails: digest sending defaults to
   draft/preview mode — nothing gets emailed for real without you
   explicitly approving a preview first.
3. **Phase 7 (backfill)** is optional and lower priority — pulling past
   weekly reports from `cabq.gov/environmentalhealth/documents` through
   the same pipeline, one request at a time. Expect older report formats
   to differ and need their own fixtures/tests.

## Resuming quickly

```
cd active/abq-inspections
python -m pip install -r requirements.txt   # if dependencies aren't already installed
python -m pytest                             # confirm nothing's broken first
```

Environment gotcha (documented in `CLAUDE.md`): this machine has two
Pythons on PATH. Bare `pytest` resolves to a Python 3.12 install without
this project's dependencies — always use `python -m pytest`, not `pytest`.

Full local pipeline, in order:
```
python -m abq_inspections.fetch
python -m abq_inspections.export archive/<newest>.pdf
python -m http.server 8000                   # then open http://localhost:8000/site/
```

## Known loose ends worth remembering

- One fixture address (`5368 PAN AMERICAN FWY NE`, NO BULL PRIME MEATS
  LLC) doesn't geocode and isn't overridden — it's a confirmed-real
  address the Census geocoder can't resolve to a building. Flagged in
  `data/geocode_cache.csv`/`latest.json`'s `unpublished` list, not
  guessed. Fine to leave as-is; only fix if it bothers you enough to look
  up a coordinate by hand for `data/geocode_overrides.csv`.
- `data/inspections.sqlite` is now committed to git (reversed from an
  earlier decision) — see NOTES.md's Phase 5 section for why this matters
  for the automation to work at all, so don't re-gitignore it later
  without re-reading that reasoning.
- The Pages-action version pins in `update.yml` were sourced from a web
  search, not a live check — see NOTES.md's Phase 5 section.
