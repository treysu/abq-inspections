"""Tests for the PDF parser, one per quirk in the handoff doc (section 2d)
plus the phase-2 spot checks against the real fixture PDF."""
from datetime import date
from pathlib import Path

import pytest

from abq_inspections.parse import (
    CLASS_LETTER_RE,
    DATE_RE,
    INSPECTION_ROW_RE,
    LEGEND_RE,
    PERMIT_RE,
    Inspection,
    ParsedReport,
    build_inspection_body,
    match_summary_and_detail,
    normalize_result,
    parse_header,
    parse_pdf,
    parse_summary,
    tag_detail_lines,
)
from abq_inspections.textutils import name_key, normalize_address, normalize_text, split_name_address

FIXTURE = Path(__file__).parent / "fixtures" / "2026-09-13.pdf"


@pytest.fixture(scope="module")
def report() -> ParsedReport:
    return parse_pdf(FIXTURE)


def by_name(report: ParsedReport, needle: str):
    return [i for i in report.inspections if needle.lower() in i.establishment_name.lower()]


# --------------------------------------------------------------------------
# Quirk-by-quirk unit tests (no PDF required)
# --------------------------------------------------------------------------

def test_quirk1_dash_variants_normalized_to_hyphen():
    assert normalize_text("Operational Status – Open") == "Operational Status - Open"
    assert normalize_text("Operational Status - Open") == "Operational Status - Open"
    assert normalize_text("ISOTOPES PARK – OVATIONS") == "ISOTOPES PARK - OVATIONS"


def test_quirk2_name_containing_dash_splits_at_last_dash_before_number():
    name, addr = split_name_address("Patel DT LLC - Del Taco - 10015 CENTRAL AVE NE")
    assert name == "Patel DT LLC - Del Taco"
    assert addr == "10015 CENTRAL AVE NE"

    name, addr = split_name_address("ISOTOPES PARK - OVATIONS - 1601 AVENIDA CESAR CHAVEZ SE")
    assert name == "ISOTOPES PARK - OVATIONS"
    assert addr == "1601 AVENIDA CESAR CHAVEZ SE"

    # No space before the hyphen at all.
    name, addr = split_name_address("CHC MGMT 2 LLC DBA Jimmy John's- 10260 Coors Bypass NW BYP NW, B1")
    assert name == "CHC MGMT 2 LLC DBA Jimmy John's"
    assert addr == "10260 Coors Bypass NW BYP NW, B1"


def test_split_name_address_ignores_hyphenated_unit_numbers():
    # The unit's hyphen ("P-12") is also followed by a digit; it must not
    # win over the real name/address separator.
    cases = {
        "5 STAR BURGERS NM INC - 5901 WYOMING BLVD NE, P-12": ("5 STAR BURGERS NM INC", "5901 WYOMING BLVD NE, P-12"),
        "EDIBLE ARRANGEMENTS - 4770 MONTGOMERY BLVD NE, B-121": ("EDIBLE ARRANGEMENTS", "4770 MONTGOMERY BLVD NE, B-121"),
        "CHIPOTLE MEXICAN GRILL - 3600 COORS BLVD NW, A-800": ("CHIPOTLE MEXICAN GRILL", "3600 COORS BLVD NW, A-800"),
        "THAI CUISINE III LLC - 6200 COORS BLVD NW, E-3": ("THAI CUISINE III LLC", "6200 COORS BLVD NW, E-3"),
        "FROST, A GELATO SHOPPE-PT0160304 - 2201 Q ST NE, 9-A": ("FROST, A GELATO SHOPPE-PT0160304", "2201 Q ST NE, 9-A"),
    }
    for line, expected in cases.items():
        assert split_name_address(line) == expected, line


def test_quirk3_messy_addresses_kept_raw_and_normalized():
    raw = "10260 Coors Bypass NW BYP NW, B1"
    assert normalize_address(raw) == "10260 COORS BYPASS NW BYP NW, B1"
    assert normalize_address("  6600 menaul blvd ne, #8001 ") == "6600 MENAUL BLVD NE, #8001"


def test_quirk4_inspection_id_can_equal_permit_number(report: ParsedReport):
    dippin = by_name(report, "DIPPIN DOT")
    same_id_as_permit = [i for i in dippin if i.inspection_id == "PT0155757"]
    assert len(same_id_as_permit) == 1
    assert same_id_as_permit[0].result == "closure"
    # The other routine inspection on the same permit/date has its own real ID.
    other = [i for i in dippin if i.inspection_id == "RT-FOODEST-088422-2026"]
    assert len(other) == 1


def test_quirk5_summary_detail_id_mismatch_logged_and_still_matched(report: ParsedReport):
    gg = by_name(report, "G & G Concessions")
    conditional = [i for i in gg if i.result == "conditional"][0]
    assert conditional.inspection_id == "RT-FOODEST-089001-2025"  # summary ID wins
    assert conditional.violations, "should still be matched to its detail block despite ID mismatch"
    assert any("089001-2025" in p and "089001-2026" in p for p in report.match_log)


def test_quirk6_detail_venue_name_more_specific_than_summary(report: ParsedReport):
    isotopes = by_name(report, "ISOTOPES PARK")
    venues = {i.venue_name for i in isotopes if i.venue_name}
    assert "Pecos River Café" in venues
    assert "Batters Up" in venues
    assert "Sugar Shack" in venues
    assert all(i.establishment_name == "ISOTOPES PARK - OVATIONS" for i in isotopes)


def test_quirk7_page_footer_mid_paragraph_stripped(report: ParsedReport):
    cpk_closure = [i for i in by_name(report, "CHICAGO PIZZA KITCHEN") if i.result == "closure"][0]
    doors_violation = [v for v in cpk_closure.violations if "Outer Openings" in v.item][0]
    assert "Page 8 of 54" not in doors_violation.observed
    assert "Page 8 of 54" not in doors_violation.code_text
    assert "tight fitting" in doors_violation.observed


def test_quirk8_missing_space_before_dash_in_date_line():
    m = DATE_RE.match("Date: 09/17/2026 - #: RT-FOODEST-089001-2026- Inspection Result: Conditional Approved")
    assert m is not None
    assert m.group(2) == "RT-FOODEST-089001-2026"
    assert m.group(3) == "Conditional Approved"


def test_quirk9_smart_quotes_and_stray_glyphs_normalized():
    assert normalize_text("PAPA JOHNS� PIZZA") == "PAPA JOHNS' PIZZA"
    assert normalize_text("cooled□") == "cooled"


def test_no_replacement_characters_survive_into_parsed_output(report: ParsedReport):
    for insp in report.inspections:
        assert "�" not in insp.establishment_name
        for v in insp.violations:
            assert "�" not in v.observed


# --------------------------------------------------------------------------
# Result enum normalization
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("Approved", "approved"),
    ("APPROVED", "approved"),
    ("Conditional Approved", "conditional"),
    ("Unsatisfactory Re-Inspection required", "unsatisfactory"),
    ("Closure Re-Inspection Required", "closure"),
])
def test_result_enum_normalization(raw, expected):
    problems: list[str] = []
    assert normalize_result(raw, problems, "ctx") == expected
    assert not problems


def test_unknown_result_is_reported_not_raised():
    problems: list[str] = []
    assert normalize_result("Some New Status", problems, "ctx") is None
    assert problems


# --------------------------------------------------------------------------
# Other documented behaviors
# --------------------------------------------------------------------------

def test_complaint_result_stored_on_inspection_not_as_a_violation(report: ParsedReport):
    bww = by_name(report, "BUFFALO WILD WINGS 610")
    approved_complaint = [i for i in bww if i.inspection_id == "COM-FOODES-089454-2026"][0]
    assert approved_complaint.complaint_substantiated is False
    assert all(v.category != "Result of a Complaint" for v in approved_complaint.violations)


def test_cac_free_text_captured_as_notes(report: ParsedReport):
    bww = by_name(report, "BUFFALO WILD WINGS 610")
    cac = [i for i in bww if i.inspection_id == "CAC-Food-089481-2026"][0]
    assert cac.notes
    assert "Violations corrected" in cac.notes


def test_inspection_with_no_violations(report: ParsedReport):
    isotopes = by_name(report, "ISOTOPES PARK")
    no_violation_insp = [i for i in isotopes if i.inspection_id == "RT-FOODEST-097648-2025"][0]
    assert no_violation_insp.violations == []


def test_corrected_on_site_flag(report: ParsedReport):
    bww = by_name(report, "BUFFALO WILD WINGS 610")
    conditional = [i for i in bww if i.inspection_id == "COM-FOODES-089472-2026"][0]
    corrected = [v for v in conditional.violations if v.corrected_on_site]
    assert corrected, "expected at least one violation flagged as corrected on site"


# --------------------------------------------------------------------------
# Phase 2 acceptance spot checks
# --------------------------------------------------------------------------

def test_at_least_55_permit_blocks(report: ParsedReport):
    assert len(report.permits) >= 55


def test_sonic_drive_in_8_closure(report: ParsedReport):
    assert report.permits["PT0044610"].operational_status == "Closed"
    sonic = by_name(report, "SONIC DRIVE IN 8")
    assert len(sonic) == 1
    assert sonic[0].permit_number == "PT0044610"
    assert sonic[0].result == "closure"


def test_chicago_pizza_kitchen_three_inspections(report: ParsedReport):
    cpk = by_name(report, "CHICAGO PIZZA KITCHEN")
    assert len(cpk) == 3
    dates = sorted(i.date for i in cpk)
    assert dates == [date(2026, 9, 15), date(2026, 9, 16), date(2026, 9, 16)]
    closure = [i for i in cpk if i.result == "closure"][0]
    assert closure.date == date(2026, 9, 15)
    assert any("sewage" in v.observed.lower() and "floor drain" in v.observed.lower() for v in closure.violations)


def test_downtown_java_joes(report: ParsedReport):
    djj = by_name(report, "Downtown Java Joe")
    assert len(djj) == 1
    assert djj[0].result == "unsatisfactory"
    assert djj[0].complaint_substantiated is True


def test_buffalo_wild_wings_two_permits(report: ParsedReport):
    bww = by_name(report, "BUFFALO WILD WINGS 610")
    assert {i.permit_number for i in bww} == {"PT0143669", "PT0143670"}


# --------------------------------------------------------------------------
# Format drift: variations seen in Oct 2025 - Feb 2026 reports (NOTES.md,
# "Format drift"). Each must parse without breaking the current format.
# --------------------------------------------------------------------------

def test_drift_legend_marker_with_leading_article():
    assert LEGEND_RE.match("Corrective Action Compliance does not represent a full routine health inspection.")
    assert LEGEND_RE.match("A Corrective Action Compliance does not represent a full routine health inspection.")
    assert not LEGEND_RE.match("09/18/2026 CAC-Food-089481-2026 Corrective Action Compliance Approved Pg. 6")


@pytest.mark.parametrize("line,page", [
    ("09/17/2026 RT-FOODEST-064968-2025 Routine Food Establishment Inspection Approved Pg. 5", 5),
    ("10/24/2025 PT0160161 Routine Mobile Food Inspection Approved Pg.13", 13),
    ("10/08/2025 CAC-Food-092024-2025 Corrective Action Compliance Approved 6", 6),
    ("12/30/2025 RT-FOODEST-010720-2025 Routine Food Establishment Inspection Approved", None),
])
def test_drift_summary_row_page_reference_variants(line, page):
    m = INSPECTION_ROW_RE.match(line)
    assert m is not None
    assert (int(m.group(5)) if m.group(5) else None) == page


def test_drift_summary_row_bare_page_keeps_result_intact():
    m = INSPECTION_ROW_RE.match(
        "10/06/2025 CAC-Food-090752-2025 Corrective Action Compliance Unsatisfactory Re-Inspection required 4"
    )
    assert m.group(3) == "Corrective Action Compliance"
    assert m.group(4) == "Unsatisfactory Re-Inspection required"
    assert m.group(5) == "4"


def test_drift_summary_row_wrapped_onto_next_line():
    lines = [
        (1, "PETER PIPER PIZZA - 4100 CENTRAL AVE SW"),
        (1, "Inspection Date Inspection ID Number Inspection Type Inspection Status Page #"),
        (1, "Food Establishment (Permit # - PT0084003) - Operational Status - Open"),
        (1, "12/12/2025 CAC-Food-115307-2025 Corrective Action Compliance Unsatisfactory Re-Inspection Pg. 28"),
        (1, "required"),
    ]
    _, _, rows, problems = parse_summary(lines)
    assert problems == []
    assert len(rows) == 1
    assert rows[0].result == "unsatisfactory"
    assert rows[0].pdf_page == 28


def test_drift_summary_establishment_without_column_header():
    """Week of 2026-10-04: the second same-named store's column header is
    missing, so its name line goes straight to its permit line. It must not
    be folded into the first store."""
    header = "Inspection Date Inspection ID Number Inspection Type Inspection Status Page #"
    lines = [
        (1, "FAMILY DOLLAR STORES/NM INC - 4201 CENTRAL AVE NW"),
        (1, header),
        (1, "Retail Food Establishment (Permit # - PT0067350) - Operational Status - Open"),
        (1, "10/08/2026 RT-RET-097726-2025 Routine Retail Food Inspection Approved Pg. 7"),
        (1, "FAMILY DOLLAR STORES/NM INC - 2801 Eubank Blvd NE"),
        (1, "Retail Food Establishment (Permit # - PT0067358) - Operational Status - Open"),
        (1, "10/09/2026 RT-RET-070233-2025 Routine Retail Food Inspection Conditional Approved Pg. 7"),
        (1, "Retail Food Establishment (Permit # - PT0067359) - Operational Status - Open"),
        (1, "10/09/2026 RT-RET-070234-2025 Routine Retail Food Inspection Approved Pg. 7"),
    ]
    establishments, permits, rows, problems = parse_summary(lines)
    assert problems == []
    assert len(establishments) == 2
    assert permits["PT0067358"].address_raw == "2801 Eubank Blvd NE"
    # A second permit directly after an inspection row stays with the same store.
    assert permits["PT0067359"].address_raw == "2801 Eubank Blvd NE"
    assert [r.address_raw for r in rows] == ["4201 CENTRAL AVE NW", "2801 Eubank Blvd NE", "2801 Eubank Blvd NE"]


@pytest.mark.parametrize("line", [
    "Food Establishment (Permit # - PT0137851) - Operational Status - Open",
    "Mobile Food - EHD (Permit # - PT0160161) - Operational Status - Open",
    "Cannabis Food Establishment (Permit # - PT0158921) - Operational Status - Open",
])
def test_drift_open_ended_permit_program_types(line):
    m = PERMIT_RE.match(line)
    assert m is not None
    assert m.group(1) in {"Food Establishment", "Mobile Food - EHD", "Cannabis Food Establishment"}


@pytest.mark.parametrize("line,insp_id", [
    ("• Date: 10/23/2025 - #: CAC-Food-098088-2025 - Inspection Result: Approved", "CAC-Food-098088-2025"),
    ("Date: 10/9/2025 #: PT0043324 Inspection Result: Approved", "PT0043324"),
])
def test_drift_date_line_variants(line, insp_id):
    m = DATE_RE.match(line)
    assert m is not None
    assert m.group(2) == insp_id
    assert m.group(3) == "Approved"


def test_drift_bulleted_date_line_starts_its_own_block():
    """A bulleted Date line must not be swallowed as a violation item of
    the previous inspection (which is what silently mis-assigned CAC notes
    and violations before this was handled)."""
    tagged = tag_detail_lines([
        (14, "JINJA BAR AND BISTRO - 8900 HOLLY ST NE, B"),
        (14, "Food Establishment Class B"),
        (14, "Date: 10/23/2025 - #: PT0080766 - Inspection Result: Approved"),
        (14, "Violation: Date Marking and Disposition"),
        (14, "• Ready-To-Eat Time/Temperature Control for Safety Food, Date Marking"),
        (14, "JINJA BAR AND BISTRO - 8900 HOLLY ST NE, B"),
        (14, "Food Establishment Class C"),
        (14, "• Date: 10/23/2025 - #: CAC-Food-098088-2025 - Inspection Result: Approved"),
        (14, "Corrective action taken during the routine inspection resulted in the facility being upgraded."),
    ])
    assert [t[0] for t in tagged].count("DATE") == 2


def test_drift_stray_bullet_artifacts_dropped():
    """Week of 2026-09-20: "• 3][" and a bare "•" after a violation's
    Observed text are PDF artifacts, not a new violation item."""
    tagged = tag_detail_lines([
        (41, "SONIC DRIVE IN OF ALBQ 1 - 531 BRIDGE BLVD SW"),
        (41, "Food Establishment Class C"),
        (41, "Date: 9/21/2026 - #: RT-FOODEST-069566-2025 - Inspection Result: Approved"),
        (41, "Violation: Plumbing"),
        (41, "• System Maintained in Good Repair"),
        (41, "- Improper repair or maintenance of any portion of the plumbing system may result in hazards."),
        (41, "Observed 3-compartment sink faucet is not maintained in good repair."),
        (41, "• 3]["),
        (41, "•"),
        (41, "Violation: Physical Facilities, Cleaning"),
        (41, "• Cleaning, Frequency and Restrictions"),
    ])
    assert [t[2] for t in tagged if t[0] == "BULLET"] == [
        "System Maintained in Good Repair",
        "Cleaning, Frequency and Restrictions",
    ]
    assert not any(t[0] == "BODY" and t[2] == "•" for t in tagged)


def test_drift_bulletless_violation_items():
    """Week of 2025-10-05: some blocks have "Violation:" lines but no "•"
    bullets, and item lines may themselves be "-"-prefixed."""
    body = [("BODY", 1, t) if not t.startswith("Violation:") else ("VIOLATION", 1, t[len("Violation: "):]) for t in [
        "- Handwashing Signage",
        "- In order to remind food employees to wash their hands a sign shall be",
        "provided at all handwashing sinks.",
        "Observed handwashing sink(s) without a handwashing sign.",
        "Location: women's restrooms",
        "Violation: Physical Facilities, Construction",
        "Floors, Walls and Ceilings-Cleanability",
        "Floors, floor coverings, walls shall be smooth.",
        "Observed floors, and walls are not smooth and easily cleanable. The surface was damaged with",
        "pooling liquid, and debris",
        "-Repairing-Premises, Structures, Attachments, and Fixtures-Method",
        "-Poor repair and maintenance compromises the functionality of the physical facilities.",
        "Observed the following areas of the facility in disrepair.",
        "Prohibition-Jewelry",
        "- Items of jewelry may collect soil.",
        "Observed employee wearing a bracelet.",
    ]]
    violations, notes, _ = build_inspection_body(body)
    assert notes is None
    assert [v.item for v in violations] == [
        "Handwashing Signage",
        "Floors, Walls and Ceilings-Cleanability",
        "Repairing-Premises, Structures, Attachments, and Fixtures-Method",
        "Prohibition-Jewelry",
    ]
    assert violations[0].code_text.startswith("In order to remind")
    assert violations[1].observed.endswith("pooling liquid, and debris")
    assert violations[2].category == "Physical Facilities, Construction"


def test_drift_bulletless_cac_notes_stay_notes():
    body = [
        ("BODY", 1, "Facility has been upgraded to Conditional Approved status."),
        ("BODY", 1, "Observed that all priority violations were corrected."),
    ]
    violations, notes, _ = build_inspection_body(body)
    assert violations == []
    assert "upgraded" in notes


def test_drift_class_line_with_suffix():
    assert CLASS_LETTER_RE.search("Food Establishment Class C - SUNNYSIDE UP").group(1) == "C"
    assert CLASS_LETTER_RE.search("Retail Food Establishment Class 4").group(1) == "4"
    assert CLASS_LETTER_RE.search("Warehouse") is None


def test_drift_title_line_more_specific_than_header_is_skipped():
    tagged = tag_detail_lines([
        (21, "SUNNYSIDE UP - SUNNYSIDE UP - 6909 MENAUL BLVD NE, 1 - Conditional Approved"),
        (21, "SUNNYSIDE UP - 6909 MENAUL BLVD NE, 1"),
        (21, "Food Establishment Class C - SUNNYSIDE UP"),
        (21, "Date: 10/9/2025 #: RT-FOODEST-092355-2025 Inspection Result: Conditional Approved"),
    ])
    assert [t[0] for t in tagged] == ["SKIP", "HEADER", "CLASS", "DATE"]


def test_drift_name_key_ignores_apostrophes_case_and_punctuation():
    assert name_key("CHURCHS CHICKEN 10386") == name_key("CHURCH'S CHICKEN 10386")
    assert name_key("Little Anitas") == name_key("Little Anita's")
    assert name_key("DENNYS 6301") == name_key("DENNY'S 6301")
    assert name_key("Chispita's") != name_key("Chipeta's")


def _insp(name, insp_id, day, result="approved", page=5, address="1 MAIN ST NE", **kw):
    return Inspection(
        establishment_name=name, address_raw=address, permit_number=None, program_type=None,
        date=date(2025, 12, day), inspection_id=insp_id, inspection_type="", result=result,
        pdf_page=page, **kw,
    )


def test_drift_match_misspelled_name_on_address_and_id():
    problems: list[str] = []
    log: list[str] = []
    summary = [_insp("Chispita's", "RT-FOODEST-107839-2025", 11, in_summary=True)]
    detail = [_insp("Chipeta's", "RT-FOODEST-107839-2025", 11, in_detail=True)]
    merged = match_summary_and_detail(summary, detail, problems, log)
    assert problems == []
    assert len(merged) == 1 and merged[0].establishment_name == "Chispita's" and merged[0].in_detail
    assert any("name disagree" in m for m in log)


def test_drift_match_date_disagreement_with_wrapped_address_on_id():
    """Little Anitas, week of 2025-12-14: summary says 12/20, detail says
    12/18, and the detail header's address lost its "NW" to a line wrap."""
    problems: list[str] = []
    log: list[str] = []
    summary = [_insp("Little Anitas", "CAC-Food-117884-2025", 20, "unsatisfactory",
                     address="10200 CORRALES RD NW", in_summary=True)]
    detail = [_insp("Little Anitas", "CAC-Food-117884-2025", 18, "unsatisfactory",
                    address="10200 CORRALES RD", in_detail=True)]
    merged = match_summary_and_detail(summary, detail, problems, log)
    assert problems == []
    assert merged[0].date == date(2025, 12, 20)
    assert any("date disagree" in m for m in log)


def test_drift_match_reworded_name_and_address_on_id():
    """Horizon Bagels, week of 2026-09-27: summary and detail disagree on
    both the name wording and the suite format, but share the inspection ID."""
    problems: list[str] = []
    log: list[str] = []
    summary = [_insp("Horizon Bagels & Cafe LLC", "COM-FOODES-092608-2026", 29,
                     address="4016 Louisiana Blvd NE, Suite D", in_summary=True)]
    detail = [_insp("HORIZON BAGELS AND CAFE", "COM-FOODES-092608-2026", 29,
                    address="4016 LOUISIANA BLVD NE, D", in_detail=True)]
    merged = match_summary_and_detail(summary, detail, problems, log)
    assert problems == []
    assert len(merged) == 1 and merged[0].establishment_name == "Horizon Bagels & Cafe LLC"
    assert merged[0].in_detail
    assert any("name disagree" in m for m in log)


def test_drift_dissimilar_name_and_address_with_same_id_is_not_matched():
    problems: list[str] = []
    summary = [_insp("SUBWAY 1234", "RT-FOODEST-107839-2025", 11, address="1 MAIN ST NE", in_summary=True)]
    detail = [_insp("SUBWAY 5678", "RT-FOODEST-107839-2025", 11, address="99 ELM ST SW", in_detail=True)]
    match_summary_and_detail(summary, detail, problems, [])
    assert len(problems) == 2


def test_drift_different_name_and_id_is_not_matched():
    problems: list[str] = []
    summary = [_insp("Chispita's", "RT-FOODEST-107839-2025", 11, in_summary=True)]
    detail = [_insp("Chipeta's", "RT-FOODEST-999999-2025", 11, in_detail=True)]
    match_summary_and_detail(summary, detail, problems, [])
    assert len(problems) == 2


def test_drift_matcher_prefers_exact_pairs_over_summary_order():
    """The CAC row comes first in the summary but its detail block is
    missing; it must not take the routine inspection's block, leaving the
    routine row unmatched."""
    problems: list[str] = []
    summary = [
        _insp("EL DORADO BAKERY", "CAC-Food-091558-2025", 7, "approved", 11, in_summary=True),
        _insp("EL DORADO BAKERY", "PT0156908", 7, "closure", 11, in_summary=True),
    ]
    detail = [_insp("EL DORADO BAKERY", "PT0156908", 7, "closure", 11, in_detail=True)]
    merged = match_summary_and_detail(summary, detail, problems, [])
    routine = [i for i in merged if i.inspection_id == "PT0156908"][0]
    assert routine.in_detail
    assert len(problems) == 1 and "CAC-Food-091558-2025" in problems[0]


def test_drift_missing_summary_page_taken_from_detail():
    summary = [_insp("WHATABURGER", "RT-FOODEST-010720-2025", 30, page=None, in_summary=True)]
    detail = [_insp("WHATABURGER", "RT-FOODEST-010720-2025", 30, page=37, in_detail=True)]
    merged = match_summary_and_detail(summary, detail, [], [])
    assert merged[0].pdf_page == 37


BACKFILL = Path(__file__).parent.parent / "archive" / "backfill"

# Oct 2025 - Feb 2026 reports and the problems each is expected to still
# report. The remaining ones are errors in the source PDF itself (a detail
# block printed under the wrong establishment/ID), which the parser should
# flag rather than guess at. See NOTES.md, "Format drift".
DRIFT_REPORTS = {
    "2025-10-05_wayback.pdf": {"CAC-Food-091558-2025", "PT0154735"},
    "2025-10-19_wayback.pdf": set(),
    "2025-11-02_wayback.pdf": set(),
    "2025-11-30_wayback.pdf": set(),
    "2025-12-07_wayback.pdf": {"CAC-Food-115307-2025", "PT0084003"},
    "2025-12-14_cabq-live.pdf": set(),
    "2025-12-21_cabq-live.pdf": set(),
    "2025-12-28_cabq-live.pdf": set(),
    "2026-01-04_cabq-live.pdf": set(),
    "2026-02-01_wayback.pdf": set(),
}


@pytest.mark.parametrize("filename", sorted(DRIFT_REPORTS))
def test_drift_real_reports_parse_with_only_known_source_errors(filename):
    path = BACKFILL / filename
    if not path.exists():
        pytest.skip(f"{path} not present")
    parsed = parse_pdf(path)
    expected_ids = DRIFT_REPORTS[filename]
    assert len(parsed.problems) == len(expected_ids), parsed.problems
    for p in parsed.problems:
        assert any(i in p for i in expected_ids), p
    assert len(parsed.inspections) > 0


def test_zero_validation_problems(report: ParsedReport):
    assert report.problems == []


def test_summary_and_detail_counts_reconcile(report: ParsedReport):
    assert all(i.in_summary and i.in_detail for i in report.inspections)


def test_header_with_report_wrapped_onto_week_line():
    # 2026-10-11 report: "Report Amended on ..." wrapped after "Report".
    header = parse_header([
        (1, "Week: October 11, 2026 to October 17, 2026 Report"),
        (1, "Amended on 10/19/2026 for clerical errors"),
    ])
    assert header.week_start == date(2026, 10, 11)
    assert header.week_end == date(2026, 10, 17)
    assert header.amended_on == date(2026, 10, 19)


def test_header_wrapped_mid_date():
    # 2026-10-25 report: the wrap split the end date across lines.
    header = parse_header([
        (1, "Consumer Health Protection Inspections"),
        (1, "Performed Week: October 25, 2026 to October 31,"),
        (1, "2026 Report Amended on 11/2/2026 for clerical"),
        (1, "errors"),
    ])
    assert header.week_start == date(2026, 10, 25)
    assert header.week_end == date(2026, 10, 31)
    assert header.amended_on == date(2026, 11, 2)
