# Parsing decisions and open questions

Things I decided one way when the handoff doc didn't fully specify, plus a
couple of things worth flagging for review.

## Decided (flag if you'd rather I did it differently)

- **`venue_name` value**: stored as the clean sub-name text ("Pecos River
  Café", "Batters Up", "Sugar Shack", "Santa Fe Trail/Pecos River") rather
  than including the leading dash the handoff's examples showed ("–
  Pecos River Café"). The dash was PDF layout, not part of the name.

- **`class` field**: the "Food Establishment Class C" line's trailing letter
  (`C`) is stored as `class`, not the whole line. Some detail blocks have no
  such line at all (see next point), in which case `class` is `None`.

- **Detail "type" line is structural, not pattern-matched**: I originally
  matched it against `(Food Establishment|Food Processor|Retail Food
  Establishment) Class <letter>`, but the fixture has at least two
  counterexamples: `Catering Class C` (an unlisted program type) and a bare
  `Warehouse` (no "Class <letter>" at all — Roadrunner Food Bank's Retail
  permit). Since program types are explicitly open-ended, I now detect a
  detail block's header line structurally (it's always exactly one or two
  lines before a `Date: ... Inspection Result: ...` line) rather than by
  matching the type line's text. This is more robust to future unlisted
  program types, but it does mean a truly malformed block (missing its
  Date line entirely) would misattribute the header — I haven't seen that
  in the fixture.

- **Matching summary rows to detail blocks (quirk #5)**: rather than a fixed
  priority list of fallbacks, I score every same-establishment/same-date
  candidate on how well it agrees (id exact match > id fuzzy match ignoring
  year suffix > result match > page match) and take the best one. This
  matters when an establishment has multiple same-day inspections that also
  share a result and page (Roadrunner Food Bank: two permits, same date,
  same result, same "Pg. 39" — only the detail block's own printed
  inspection ID disambiguates which is which).

- **`problems` vs `match_log`**: section 2e says validation failures should
  block publishing. I did *not* treat a resolved quirk-#5 fallback match
  (summary/detail ID or page disagreement) as a `problems` entry, since
  that's an expected, already-handled discrepancy in the source PDF, not a
  parse failure. Those go to `match_log` instead. `problems` is reserved
  for things that should actually stop publication (no match found at all,
  an unrecognized result value, a date outside the report window, an
  unrecognized summary line). The fixture currently produces zero
  `problems` and 3 `match_log` entries (1 ID mismatch pair at G&G
  Concessions, 1 page-mismatch pair at Perico's De Albuquerque).

- **U+FFFD → apostrophe**: pdfplumber renders some apostrophes in this PDF
  as the Unicode replacement character. Every instance I found in the
  fixture ("establishment's", "Jimmy John's", "PAPA JOHNS' PIZZA") is a
  possessive/contraction apostrophe, so I normalize U+FFFD to `'`
  unconditionally. If a future report uses U+FFFD for something else, this
  would silently mangle it — worth re-checking if `�`-derived text
  ever looks wrong in an export.

- **Validation date window**: "within a few days" (section 2e) isn't a
  number. I used `week_start - 3 days` to `week_end + 14 days`, generous
  enough for the "inspections may have occurred after the listed dates"
  note without being unbounded. Not tested against real drift; may need
  tightening once we see more weeks.

- **Reversed in Phase 5: `data/inspections.sqlite` is now committed, not
  gitignored.** I originally reasoned it was fully derivable from the
  archived PDFs so didn't need to be tracked. That's true for a single
  machine, but breaks under GitHub Actions' ephemeral runners: each
  scheduled run starts from a fresh checkout, and the map needs
  *accumulated* multi-week history (`export.py` builds "full inspection
  history" from whatever's already in the DB). If the DB isn't committed,
  every run would start from an empty database and each week's export
  would wipe out every previous week's data instead of adding to it. The
  DB has to round-trip through git for the automation to work at all.

## Format drift (Oct 2025 - Feb 2026 reports)

The city's layout drifts from week to week. The ten reports in
`archive/backfill/` from 2025-10-05 through 2026-02-01 (see
`archive/backfill/sources.csv`) all use the same overall structure as the
current format, but with small variations that each broke the parser. The
parser now accepts all of them, and still parses the current format with
zero problems and identical output. Each has a `test_drift_*` test, and
`test_drift_real_reports_parse_with_only_known_source_errors` parses all ten
real files.

| Variation | Seen in | Handling |
|---|---|---|
| Legend starts "A Corrective Action Compliance does not represent" | all ten | `LEGEND_RE` allows a leading article. If no legend is found at all, the summary ends where the detail section begins (logged in `match_log`) rather than failing. |
| Summary row ends in a bare page number ("Approved 6") or none at all | 10-05, 12-28, 01-04 | Page reference optional in `INSPECTION_ROW_RE`. A missing page is taken from the matched detail block. |
| Summary row's result wrapped onto the next line, after the page ("...Re-Inspection Pg. 28" / "required") | 12-07 | The two lines are rejoined when a date-prefixed line doesn't match alone. |
| Permit types "Mobile Food - EHD", "Cannabis Food Establishment" | 5 reports | `PERMIT_RE` accepts any program type. |
| Detail Date line prefixed with a bullet ("• Date: ...") | 10-19, 12-14 | Optional bullet in `DATE_RE`. Before this, the line was tagged as a violation item, silently merging a CAC block into the previous inspection and cross-matching violations. |
| Date line without " - " separators ("Date: 10/9/2025 #: X Inspection Result: Y") | 10-05 | Separators optional in `DATE_RE`. |
| Title line more specific than the header ("SUNNYSIDE UP - SUNNYSIDE UP - ...") | 10-05 | `_title_line_is_skip` accepts a venue suffix on either side. |
| Class line with a suffix ("Food Establishment Class C - SUNNYSIDE UP") | 10-05 | `CLASS_LETTER_RE` no longer anchored to end of line. |
| Violations with no "•" bullets, items bare or "-"-prefixed | 10-05 (4 blocks) | Positional rule in `build_inspection_body`, only for blocks with `Violation:` lines and no bullets. Before this, those write-ups (one with 37 violations) landed entirely in `notes`. |
| Name spelled differently in summary vs detail (apostrophes, case, typo) | 5 reports | Names compared by `textutils.name_key`. A name *or date* that still disagrees is matched only if the inspection ID and address both agree (address by prefix, since a header's address can wrap onto the class line). Logged in `match_log`. |

Also changed: the matcher now assigns summary/detail pairs best-score-first
across the whole report instead of greedily in summary order. Greedy order
let a CAC row with no detail block take its routine inspection's block,
leaving the routine row unmatched.

**Remaining problems are source errors, not parse failures.** Two reports
still produce `problems`, both because the city printed a detail block under
the wrong establishment or inspection ID. The parser flags these rather than
guessing, so `export.py` will refuse to publish those two weeks as-is:

- 2025-10-05: EL DORADO BAKERY's CAC write-up (`CAC-Food-091558-2025`) is
  printed under ELOTES EL VIEJITO's header and permit ID (`PT0154735`).
- 2025-12-07: PETER PIPER PIZZA's CAC (`CAC-Food-115307-2025`, 12/12) is
  printed with the routine inspection's ID and date (`PT0084003`, 12/09).

**Not fixed:** some text in the 2025-10-05 report extracts with spaces
inside words ("Food Stora ge C o ntain ers"). That's pdfplumber's character
spacing on that PDF. Changing extraction tolerances globally would risk the
current format, so it's left as-is. It affects readability of those
violation items, not structure.

**Stray bullets are dropped.** The 2026-09-20 report has "• 3][" and a bare
"•" after a violation's Observed text (SONIC DRIVE IN OF ALBQ 1, p.41). The
"• 3][" line was parsed as a fake fourth violation. Bullet lines with no
letters are now skipped while tagging. As a side effect, trailing "•"
characters are also gone from three Observed strings in 2025-11-02.

## Not yet wired up

`db.py` has the full schema from section 3 but only `report_versions` is
used so far (by `fetch.py`). The establishments/permits/inspections/
violations upsert logic (including "replace this week's rows inside one
transaction" for amended reports) is not implemented yet — that's Phase
4 work, once the map export actually needs to read that data. `geocode.py`
currently takes a PDF path directly (parses it, geocodes its establishment
addresses) rather than reading from the DB, for the same reason.

## Phase 3 (geocoding) decisions

- **Single-address endpoint only, not the batch CSV-upload endpoint.** A
  week's report has ~40-60 unique addresses; looping single requests is
  simpler than building/parsing the batch endpoint's multipart CSV
  round-trip for no real benefit at this volume. Revisit for Phase 7
  backfill if geocoding hundreds of historical addresses at once turns out
  to be slow.

- **Two fallback retries before giving up on an address**: (1) drop
  anything after the first comma (a trailing unit/suite sometimes prevents
  a match even though the base street address alone resolves — this fixed
  "5900 EUBANK ST NE, E18" in the fixture) and (2) retry against the
  `Public_AR_Census2020` benchmark instead of the default
  `Public_AR_Current` (some address ranges are only present in one vintage
  — this fixed "9150 MCMAHON NW"). Each fallback multiplies the confidence
  score down a notch since it means the literal address as printed didn't
  resolve as-is.

- **`data/geocode_overrides.csv` has one entry**: `10701 COORS RD NW` (IL
  VICINO INTERNATIONAL LLC), which the Census geocoder can't resolve at all
  even with both fallbacks above. I confirmed the address is real (a
  Corrales Rd NW shopping center — Dollar Tree, Wild Birds Unlimited, etc.
  share the number) and got coordinates from OpenStreetMap/Nominatim as a
  one-time manual lookup, not part of the automated pipeline.

- **One address still unresolved and flagged, not overridden**: `5368 PAN
  AMERICAN FWY NE` (NO BULL PRIME MEATS LLC). I confirmed via USDA FSIS
  records that this is a real establishment at that address, but couldn't
  get a confident coordinate for the specific building (only road
  centerline matches came back from Nominatim) — left as a flagged
  no-match rather than guess-publish a pin. `python -m abq_inspections.geocode`
  reports 42/43 fixture addresses (97.7%) inside the bounding box with this
  one address listed as the remainder, clearing the ≥95% bar.

## Phase 4 (map) decisions

- **`db.py`'s upserts are now wired up**, in `export.py`'s `ingest()`
  (parse → geocode → upsert establishments/permits → replace this week's
  inspections+violations in one transaction). `replace_week_inspections`
  deletes *every* inspection tied to *any* `report_versions` row for that
  `week_start` (including the current one) before inserting fresh rows, so
  both "re-run export for the same fetch" and "an amended report arrived"
  are the same code path — bulk delete-then-insert, not per-row upsert.
  Confirmed by `test_reingesting_same_report_is_idempotent` and
  `test_amended_report_replaces_not_duplicates`.

- **One establishment = one map pin**, even when it holds several permits
  or sub-venues (Isotopes Park's concession stands are 4 permits, 1
  establishment row, 1 pin with all 5 inspections in its history,
  `venue_name` distinguishing which stand each one was).

- **An establishment with no usable geocode is silently excluded from the
  GeoJSON**, not shown with a null/placeholder location — `latest.json`'s
  `unpublished` list is where that shows up instead, so the map itself
  never has a broken pin.

- **Filter semantics**: an establishment is visible if *any* inspection in
  its history matches *all* active filters simultaneously (result, date
  range, type bucket, violation category) *and* its name matches the
  search box. I considered gating visibility on only the *latest*
  inspection instead, but that would hide an establishment whose most
  recent record is a Corrective Action Compliance follow-up even though
  the routine inspection just before it is exactly what a "Routine" filter
  is looking for. Pin color and the popup's "latest result" summary always
  reflect the single most recent inspection regardless of filters — only
  visibility is filtered, not the summary.

- **Date range reference point is the report's `week_end`**, not the
  browser's current date, so "last week" / "30 days" / "90 days" stay
  meaningful regardless of when the map happens to be opened relative to
  when it was generated.

- **Inspection type buckets** (`routine` / `complaint` / `other`) are a
  substring match on `inspection_type` (contains "Routine" / "Complaint" /
  neither). "Corrective Action Compliance" and "Routine Food Processor
  Inspection" fall into `other` and `routine` respectively — the bucket
  set may need revisiting once more inspection-type strings show up in
  later weeks.

- **Marker fan-out uses a fixed small radius (~35m) with no clustering
  library**, per no-build-step constraint. Verified against the fixture's
  two coincident-address groups (Isotopes Park's 4 establishments at the
  ballpark, EGOODNESS/FOODWORKS@NETFLIX sharing an address) — fanned points
  land 61-95m apart, distinguishable at any zoom level a user would
  actually use.

- **Verified in a real browser**, not just unit tests: launched Chrome
  headlessly via `playwright-core` against a local static server, checked
  zero console errors, clicked a marker and the "details" toggle, drove
  every filter control and confirmed the establishment count changed, and
  checked a 390px-wide mobile viewport (found and fixed a real bug this
  way: the footer disclaimer was a flex container with bare text +  a link
  as direct children, which Flexbox lays out as separate items in a row
  instead of wrapping like a paragraph — looked fine on desktop, badly
  overlapped the map on mobile. Fixed by making the footer `display: block`
  under the mobile breakpoint).

## Phase 5 (automation) decisions

- **One job, not two.** I initially split fetch/parse/export from the Pages
  deploy into separate jobs (so each could have a narrower `permissions`
  block), but a second job means a second `actions/checkout`, which
  re-fetches the commit that *triggered* the workflow — not the commit the
  first job just pushed. That would deploy stale `site/data` to Pages one
  run behind. Keeping it one job means the Pages deploy steps use the
  exact `site/` directory already on disk after the commit step, no
  re-checkout, no staleness window. The tradeoff is the single job carries
  the union of permissions (`contents: write`, `issues: write`,
  `pages: write`, `id-token: write`) instead of a tighter split — an
  acceptable simplification for a single-purpose personal project.

- **Pages only redeploys when something was actually committed** (gated on
  the commit step's own `committed` output), which also covers "validation
  failed" for free: no commit → no redeploy → the live map keeps showing
  last week's good data, per the guardrail.

- **No `--label` on the failure issue.** `gh issue create --label` errors
  if the label doesn't already exist, and a brand-new repo won't have one.
  Rather than add an untested "create the label if missing" step for a
  workflow I can't dry-run against real GitHub infra yet, I left the issue
  unlabeled. Worth revisiting once the workflow's actually run once.

- **`data/inspections.sqlite` had to stop being gitignored** — see the
  entry above under Phase 3/DB notes. This was a real correctness bug I
  caught while designing this phase, not a Phase 5-specific choice: without
  it, every scheduled run would start from an empty DB and each week would
  overwrite the last instead of accumulating history.

- **Not yet tested end-to-end.** No GitHub remote exists yet (you chose to
  hold off), and neither `act` nor `gh` is available in this environment to
  simulate the workflow locally. I validated what I could: the YAML parses,
  the git/bash logic in each step was dry-run separately against a scratch
  git repo, and the Python steps it calls (`fetch`, `export`) each have
  their own passing test suites plus a `GITHUB_OUTPUT`-writing code path
  tested directly. The step sequencing, conditionals, and the Pages deploy
  itself are unverified until it runs against real GitHub Actions.

- **Action version pins** (`actions/configure-pages@v6`,
  `actions/upload-pages-artifact@v5`, `actions/deploy-pages@v5`) are based
  on a web search against GitHub's release pages, not a live check from
  inside this environment (no network path to the Marketplace API from
  here). I picked v5 for upload-pages-artifact specifically because
  GitHub deprecated the v3 artifact actions in Dec 2024 and v3 no longer
  works reliably — using an old pin here isn't just "outdated," it can
  actively fail. If the first real run 404s on an action version, that's
  the first thing to check.
