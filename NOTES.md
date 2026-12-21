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

- **The DB is a build output again** (superseded the Phase 5 decision to
  commit `data/inspections.sqlite`). See "Rebuild from the archive" below:
  every build re-ingests the whole archive into a fresh DB, so there is no
  accumulated state for the DB to carry between runs.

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

- *(Superseded Dec 2026: such establishments now appear in the list,
  marked "not on map".)* **An establishment with no usable geocode is silently excluded from the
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

- *(Dec 2026: briefly replaced by clustering, then restored as fixed dots; see "Site v2".)* **Marker fan-out used a fixed small radius (~35m) with no clustering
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

- *(Superseded Dec 2026; see below for the current workflow.)* Earlier
  versions deployed only after committing new data, committed the DB, and
  left the failure issue unlabeled.

- **Not yet tested end-to-end.** No GitHub remote exists yet (you chose to
  hold off), and neither `act` nor `gh` is available in this environment to
  simulate the workflow locally. I validated what I could: the YAML parses,
  the git/bash logic in each step was dry-run separately against a scratch
  git repo, and the Python steps it calls (`fetch`, `export`) each have
  their own passing test suites plus a `GITHUB_OUTPUT`-writing code path
  tested directly. The step sequencing, conditionals, and the Pages deploy
  itself are unverified until it runs against real GitHub Actions.

- **Action version pins** were checked on 2026-12-08 with `git ls-remote`
  against each action's repo: checkout v7, setup-python v7, cache v6,
  configure-pages v6, upload-pages-artifact v5, deploy-pages v5 are the
  current majors.

## Rebuild from the archive (Dec 2026)

- **The archive is the only source of truth.** `archive/*.pdf` (live
  fetches, `<week>_v<n>.pdf`) plus `archive/backfill/*.pdf`, with
  `archive/manifest.csv` recording each live fetch's hash and time.
  `python -m abq_inspections.build` parses every file into a fresh DB and
  writes the whole deployable site to `dist/`. The DB, `dist/` and the
  parse cache (`build/`) are gitignored.
  - Why: committing a 3.5 MB SQLite binary every week would add roughly
    180 MB/year of git history, and a DB that accumulates state makes
    parser fixes hard to apply to past weeks. Rebuilding means a parser
    fix improves every week on the next build. (The first rebuild already
    did this: three 2025-11-02 observations lost stray trailing `�`
    characters that an older parser had kept.)
  - Cost: about 10 s per PDF to parse, so a cold build of 19 PDFs takes
    about 2.5 minutes. Parses are cached in `build/parse-cache/` keyed by
    PDF hash plus a hash of `parse.py`/`textutils.py`, so warm builds
    take about 3 s. CI restores that cache with `actions/cache`.
- **A PDF that fails validation is skipped, not fatal.** It's logged, its
  parse report goes to `build/parse-reports/`, it's listed in
  `latest.json`'s `skipped_reports` (and on the About page), and
  everything else still publishes. This reproduces exactly the old
  "2 backfill files not loaded" state with no special-casing. In CI, if the
  *newly fetched* PDF is the one that failed, the workflow opens a labeled
  `parse-failure` issue. The PDF itself is still committed, since the City
  overwrites it and the commit is the only copy that will exist.
- **`fetch.py` no longer touches the DB**: a download is "new" if its
  sha256 matches no PDF anywhere under `archive/`.
- **Stable place ids** (`<slug>-<6 hex of sha1(name|address_norm)>`)
  replace DB row ids in URLs, so `#place=...` links survive rebuilds.
- **No hard-coded contact in the User-Agent.** It used to embed a personal
  email, which would have been public once the repo was. Now it's read
  from `ABQ_CONTACT` (a repo *variable* in CI) and omitted if unset.

## Site v2 (Dec 2026)

- **Data split**: `data/index.json` (all places, slim per-inspection
  records for filtering: 274 KB, 41 KB gzipped) plus
  `data/places/<id>.json` loaded on demand. Replaced a 3.5 MB GeoJSON.
- **Everything in the URL hash** (`q`, `r`, `t`, `d`, `w`, `c`, `sort`,
  `place`), so any view can be shared. Opening a place pushes a history
  entry (Back closes it); filter changes replace the entry.
- **No clustering: one fixed dot per restaurant** (canvas `circleMarker`s,
  worst results drawn on top, radius grows with zoom, shared addresses
  fanned out ~20m). Leaflet.markercluster was tried and dropped: cluster
  circles sit at the average position of their members (often empty
  ground) and regroup on every zoom, which read as markers jumping to odd
  places. An earlier CSS bug (`position` set on cluster icons, displacing
  them by up to ~1700px) made it worse. Rule kept from that bug: never set
  `position` on a Leaflet marker icon class. The e2e suite checks that
  every dot keeps identical coordinates through zoom, pan and drag.
- **Theme switch** (top bar): cycles System → Light → Dark, saved in
  localStorage (`abq-theme`). `site/theme.js` loads synchronously in
  `<head>` and sets `<html data-theme>` to the *effective* theme before
  first paint; all dark styling keys off `[data-theme="dark"]`, not
  `prefers-color-scheme`. Without JS the site renders light.
- **Tiles: standard OpenStreetMap.** CARTO basemaps were tried and now
  return "API KEY REQUIRED" tiles. Dark mode inverts the OSM tile pane
  with a CSS filter instead of loading a second tile set.
- **Data quirk found**: 5 violations (older backfill reports) parse with an
  empty `category`, and their `item` text looks like inspector notes
  rather than a violation title. They're kept in the data but left out of
  the category filter and shown without a category chip. Worth a parser
  look sometime.
- **Browser-tested** with Playwright (desktop, mobile 390px, dark mode):
  51 checks covering search, filters, deep links, back/forward, Escape,
  near me (mocked geolocation), the theme switch, marker placement, PDF links, About page, and downloads.

## Site v3: data fixes and map encoding (Dec 2026)

- **Name/address split and unit numbers.** `split_name_address` used the
  right-most hyphen followed by a digit, which is the hyphen *inside* a
  unit like "P-12" or "B-121": "5 STAR BURGERS NM INC - 5901 WYOMING BLVD
  NE, P-12" became name "...WYOMING BLVD NE, P", address "12". A hyphen now
  only counts when a street follows it (number, then a word); the old rule
  is the fallback. A full rebuild changed exactly the 4 affected
  establishments and nothing else.
- **Geocoding: the quadrant check.** The Census geocoder often ignores
  NE/NW/SE/SW. On Central Ave it returned the west-side match for NE
  addresses and an SE match for SW ones, some at confidence 1.0, so about
  22 restaurants were plotted several km away. Every candidate is now
  checked against the address's quadrant, using Central (N/S) and the
  railroad (E/W) as rough polylines (Central's bend at Old Town is sampled
  from OpenStreetMap) with ~1 km tolerance. `geocode_one` order: Census
  match in the right quadrant; else OpenStreetMap (Nominatim) with the
  exact house number and the street's first word in its road name; else
  if both sources agree on a different quadrant, the report's quadrant is
  the typo ("4400 WYOMING BLVD NW"); else no match. A wrong-side point is
  never published. `python -m abq_inspections.geocode --recheck` re-geocodes
  every cached row the current rules reject.
- **Still unmapped (3):** two Pan American Fwy frontage addresses
  (OpenStreetMap knows the road, not the numbers) and "100 Coors AVE SW"
  (ambiguous). Add to `data/geocode_overrides.csv` if a source turns up.
- **Several permits per place.** Applebee's, supermarkets, etc. hold
  separate permits (kitchen/bar, deli/bakery) and each is inspected, so
  one date can appear 2-3 times. Not duplicates. History now carries
  `permit_number`; the detail view labels permits and explains, and the
  list counts inspection *dates*.
- **Default period: last 6 months**, in a select at the front of the
  toolbar (30 / 90 days, 6 months, 1 year, all time; `d=all` in the hash).
  Old results say little about a kitchen now; all time stays one click away,
  and the count line offers "Include N older restaurants".
- **Closures panel collapsed** into a one-line toggle in the summary card
  ("Last 30 days: 12 closures, 9 failed inspections") so the controls sit
  near the top.
- **Marker encoding.** Shape *and* color by latest result (circle /
  diamond / triangle / square with a cross), so orange vs red doesn't
  carry meaning alone; size grows with severity; the same shapes appear in
  list badges, filters and the legend. A ring in the earlier result's color
  marks a failed inspection or closure earlier in the period than a better
  latest result (an earlier "conditional" is too mild to flag). Rings are
  drawn from zoom 12 up; below that they merge into a tangle.
- **Muted base map in light mode** (`saturate(0.2)` on the tile pane):
  OpenStreetMap's red highways, hatched military land and triangle peak
  symbols competed with the markers.
- **Phone map fit.** The map is hidden behind the list at load, so fitting
  happens the first time it's shown, with small padding so the city fits at
  zoom 11 (fractional zoom also fixed it but drew seams between tiles).
- Browser checks are now 62 (period default, all-time, collapsed closures,
  rings, legend, toolbar on one row, phone map zoom).
