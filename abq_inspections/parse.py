"""Parse a CHPD weekly inspection PDF into structured records.

The PDF is not a real table: it's plain text laid out to look like one. We
extract text page by page and walk it with a small line-tagging state
machine rather than relying on any table-extraction library. See the
handoff doc (section 2) for the format this is reverse-engineered from, and
NOTES.md for parsing decisions that weren't fully specified there.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

import pdfplumber

from .textutils import PAGE_FOOTER_RE, name_key, normalize_address, normalize_text, split_name_address

RESULT_MAP = {
    "approved": "approved",
    "conditional approved": "conditional",
    "unsatisfactory re-inspection required": "unsatisfactory",
    "closure re-inspection required": "closure",
}
VALID_RESULTS = set(RESULT_MAP.values())

# Minimum difflib ratio between `name_key`s for an exact-inspection-ID match
# whose names and addresses both differ. "Horizon Bagels & Cafe LLC" vs
# "HORIZON BAGELS AND CAFE" is 0.83; "SUBWAY 1234" vs "SUBWAY 5678" is 0.64.
NAME_SIMILARITY_MIN = 0.8

# The report's layout drifts between weeks (see NOTES.md, "Format drift"), so
# the patterns below match on the stable parts of each line and tolerate
# the variations seen so far rather than pinning exact text. Anything they
# still don't recognize surfaces as a `problems` entry, never a silent skip.

_RESULT_ALT = (
    r"Approved|Conditional Approved|Unsatisfactory Re-Inspection Required|Closure Re-Inspection Required"
)

COLUMN_HEADER_RE = re.compile(r"^Inspection Date\s+Inspection ID\b.*\bPage\s*#?$", re.IGNORECASE)
# Current reports start the legend with "Corrective Action Compliance does
# not represent ..."; Oct 2025-Feb 2026 reports prefix it with "A ".
LEGEND_RE = re.compile(r"^(?:An?\s+)?Corrective Action Compliance does not represent", re.IGNORECASE)

# Program type is open-ended: besides Food Establishment / Food Processor /
# Retail Food Establishment, older reports have "Mobile Food - EHD" and
# "Cannabis Food Establishment".
PERMIT_RE = re.compile(
    r"^(.+?)\s*\(Permit\s*#\s*-\s*(.+?)\)\s*-\s*Operational Status\s*-\s*(.+)$", re.IGNORECASE
)
# Trailing page reference is "Pg. 5" in current reports, a bare "5" in some
# older ones, and occasionally missing altogether (taken from the matched
# detail block instead).
INSPECTION_ROW_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{4})\s+(\S+)\s+(.+?)\s+"
    rf"({_RESULT_ALT})"
    r"(?:\s+(?:Pg\.?\s*)?(\d+))?$",
    re.IGNORECASE,
)
ROW_DATE_PREFIX_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}\s")
TRAILING_PAGE_RE = re.compile(r"(\s+(?:Pg\.?\s*)?\d+)$", re.IGNORECASE)
# Usually "Food Establishment Class C", but can carry a suffix ("Food
# Establishment Class C - SUNNYSIDE UP").
CLASS_LETTER_RE = re.compile(r"\bClass\s+([A-Za-z0-9]+)\b")
# Some older reports put a bullet in front of a detail block's Date line,
# and some drop the " - " separators ("Date: 10/9/2025 #: PT0043324
# Inspection Result: Approved").
DATE_RE = re.compile(
    r"^(?:[•*]\s*)?Date:\s*(\d{1,2}/\d{1,2}/\d{4})\s*-?\s*#:\s*(.+?)\s*-?\s*Inspection Result:\s*(.+)$",
    re.IGNORECASE,
)
VIOLATION_RE = re.compile(r"^Violation:\s*(.+)$")
BULLET_RE = re.compile(r"^[•]\s*(.+)$")
TITLE_RESULT_RE = re.compile(rf"^(.+) - ({_RESULT_ALT})$", re.IGNORECASE)
# The header's line wrapping shifts from week to week (mid-date, mid-phrase),
# so these are searched against the header lines joined with spaces, not
# matched per line.
_HEADER_DATE = r"(?:[A-Za-z]+\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}/\d{1,2}/\d{4})"
WEEK_RE = re.compile(
    rf"\bWeek:?\s*({_HEADER_DATE})\s+(?:to|through|-)\s+({_HEADER_DATE})", re.IGNORECASE
)
AMENDED_RE = re.compile(r"\bAmended on (\d{1,2}/\d{1,2}/\d{4})", re.IGNORECASE)


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class ReportHeader:
    week_start: date
    week_end: date
    amended_on: date | None


@dataclass
class Permit:
    permit_number: str
    program_type: str
    operational_status: str
    establishment_name: str
    address_raw: str


@dataclass
class Establishment:
    name: str
    address_raw: str


@dataclass
class Violation:
    category: str
    item: str
    code_text: str
    observed: str
    corrected_on_site: bool


@dataclass
class Inspection:
    establishment_name: str
    address_raw: str
    permit_number: str | None
    program_type: str | None
    date: date
    inspection_id: str
    inspection_type: str
    result: str
    pdf_page: int | None
    class_: str | None = None
    venue_name: str | None = None
    complaint_substantiated: bool | None = None
    notes: str | None = None
    violations: list[Violation] = field(default_factory=list)
    in_summary: bool = False
    in_detail: bool = False


@dataclass
class ParsedReport:
    header: ReportHeader
    # Keyed by (name, normalize_address(address_raw)): chains without store
    # numbers repeat a name across locations ("FAMILY DOLLAR STORES/NM INC").
    establishments: dict[tuple[str, str], Establishment]
    permits: dict[str, Permit]
    inspections: list[Inspection]
    problems: list[str]
    match_log: list[str]


# --------------------------------------------------------------------------
# Text extraction
# --------------------------------------------------------------------------

def extract_lines(pdf_path: str | Path) -> list[tuple[int, str]]:
    """Return (page_number, line_text) pairs for the whole PDF.

    Page-footer lines ("Page 12 of 54") are dropped here rather than kept
    and skipped later, since they can land in the middle of a wrapped
    paragraph (quirk #7) and we want the lines on either side to butt up
    against each other as if the footer were never there.
    """
    lines: list[tuple[int, str]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            text = normalize_text(page.extract_text() or "")
            for raw_line in text.split("\n"):
                line = raw_line.strip()
                if not line or PAGE_FOOTER_RE.match(line):
                    continue
                lines.append((page_num, line))
    return lines


_WEEK_DATE_FORMATS = ("%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y", "%m/%d/%Y")


def parse_date_range_text(text: str) -> date:
    cleaned = re.sub(r"\s+", " ", text.strip().rstrip("."))
    cleaned = re.sub(r"^Sept\b", "Sep", cleaned, flags=re.IGNORECASE)
    for fmt in _WEEK_DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized week date {text!r}")


def parse_mdy_slash(text: str) -> date:
    return datetime.strptime(text.strip(), "%m/%d/%Y").date()


def parse_header(lines: list[tuple[int, str]]) -> ReportHeader:
    text = " ".join(line for _, line in lines[:15])
    m = WEEK_RE.search(text)
    if not m:
        raise ValueError("Could not find 'Week: <start> to <end>' header line")
    week_start = parse_date_range_text(m.group(1))
    week_end = parse_date_range_text(m.group(2))
    m = AMENDED_RE.search(text)
    amended_on = parse_mdy_slash(m.group(1)) if m else None
    return ReportHeader(week_start, week_end, amended_on)


def normalize_result(raw: str, problems: list[str], context: str) -> str | None:
    key = raw.strip().lower()
    if key not in RESULT_MAP:
        problems.append(f"{context}: unknown result value {raw!r}")
        return None
    return RESULT_MAP[key]


# --------------------------------------------------------------------------
# Summary section (2b)
# --------------------------------------------------------------------------

def is_column_header(line: str) -> bool:
    return bool(COLUMN_HEADER_RE.match(line))


def find_legend_marker(lines: list[tuple[int, str]]) -> int | None:
    for i, (_, line) in enumerate(lines):
        if LEGEND_RE.match(line):
            return i
    return None


def find_summary_end(lines: list[tuple[int, str]], match_log: list[str]) -> int:
    """Index one past the summary section's last line.

    Normally that's the legend paragraph's first line. If a future report
    rewords or drops the legend, fall back to the start of the detail
    section: the summary then includes whatever sits between the last
    summary row and the first detail block, and any of that which isn't a
    summary line gets reported as an unrecognized line rather than hidden.
    """
    marker_idx = find_legend_marker(lines)
    if marker_idx is not None:
        return marker_idx
    match_log.append("Legend paragraph not found; summary section ends where the detail section begins")
    return find_detail_start(lines, 0)


def find_summary_start(lines: list[tuple[int, str]], marker_idx: int) -> int:
    for i in range(marker_idx):
        if i + 1 < len(lines) and is_column_header(lines[i + 1][1]):
            return i
    raise ValueError("Could not find first establishment header in summary section")


def find_detail_start(lines: list[tuple[int, str]], marker_idx: int) -> int:
    """Find the first line of the detail section: the header line of the
    first inspection block. Located by finding the first real "Date: ... -
    Inspection Result: ..." line and walking back over its header/type
    lines (and an optional preceding title-with-result line, quirk 2e)."""
    first_date_idx = None
    for i in range(marker_idx, len(lines)):
        if DATE_RE.match(lines[i][1]):
            first_date_idx = i
            break
    if first_date_idx is None or first_date_idx < marker_idx + 2:
        raise ValueError("Could not find first detail block after legend")
    start = first_date_idx - 2
    if start > 0 and _title_line_is_skip(lines[start - 1][1], lines[start][1]):
        start -= 1
    return max(start, marker_idx)


def parse_summary(
    lines: list[tuple[int, str]],
) -> tuple[dict[tuple[str, str], Establishment], dict[str, Permit], list[Inspection], list[str]]:
    establishments: dict[tuple[str, str], Establishment] = {}
    permits: dict[str, Permit] = {}
    inspections: list[Inspection] = []
    problems: list[str] = []

    current_est: Establishment | None = None
    current_permit: Permit | None = None

    i = 0
    n = len(lines)
    while i < n:
        page, line = lines[i]

        if is_column_header(line):
            i += 1
            continue

        # An establishment line is normally followed by the column header,
        # but the source PDF occasionally omits it and goes straight to the
        # permit line ("FAMILY DOLLAR STORES/NM INC - 2801 Eubank Blvd NE",
        # week of 2026-10-04). Without this, that establishment's permit and
        # inspections get attributed to the previous establishment.
        next_line = lines[i + 1][1] if i + 1 < n else ""
        if is_column_header(next_line) or (
            PERMIT_RE.match(next_line) and not PERMIT_RE.match(line) and not ROW_DATE_PREFIX_RE.match(line)
        ):
            name, address = split_name_address(line)
            current_est = establishments.setdefault(
                (name, normalize_address(address)), Establishment(name, address)
            )
            current_permit = None
            i += 1
            continue

        m = PERMIT_RE.match(line)
        if m:
            program_type, permit_number, operational_status = m.groups()
            if current_est is None:
                problems.append(f"Summary line {i}: permit line with no establishment context: {line!r}")
                i += 1
                continue
            current_permit = Permit(permit_number, program_type, operational_status, current_est.name, current_est.address_raw)
            permits[permit_number] = current_permit
            i += 1
            continue

        m = INSPECTION_ROW_RE.match(line)
        consumed = 1
        if not m and i + 1 < n and ROW_DATE_PREFIX_RE.match(line):
            # A long result wraps onto the next line, after the page number:
            # "... Unsatisfactory Re-Inspection Pg. 28" / "required".
            rejoined = TRAILING_PAGE_RE.sub(lambda pm: " " + lines[i + 1][1] + pm.group(1), line)
            m = INSPECTION_ROW_RE.match(rejoined)
            consumed = 2
        if m:
            date_s, insp_id, insp_type, result_s, pdf_page_s = m.groups()
            if current_est is None or current_permit is None:
                problems.append(f"Summary line {i}: inspection row with no establishment/permit context: {line!r}")
                i += consumed
                continue
            result = normalize_result(result_s, problems, f"Summary row {insp_id}")
            inspections.append(Inspection(
                establishment_name=current_est.name,
                address_raw=current_est.address_raw,
                permit_number=current_permit.permit_number,
                program_type=current_permit.program_type,
                date=parse_mdy_slash(date_s),
                inspection_id=insp_id,
                inspection_type=insp_type.strip(),
                result=result or "",
                pdf_page=int(pdf_page_s) if pdf_page_s else None,
                in_summary=True,
            ))
            i += consumed
            continue

        problems.append(f"Summary line {i} (page {page}) not recognized: {line!r}")
        i += 1

    return establishments, permits, inspections, problems


# --------------------------------------------------------------------------
# Detail section (2c)
# --------------------------------------------------------------------------

def _title_line_is_skip(text: str, next_text: str) -> bool:
    m = TITLE_RESULT_RE.match(text)
    if not m:
        return False
    title_name, title_addr = split_name_address(m.group(1))
    next_name, next_addr = split_name_address(next_text)
    if next_addr != title_addr:
        return False
    # Either side can carry a venue suffix the other lacks: the header line
    # ("ISOTOPES PARK - OVATIONS - Batters Up") or, in some older reports,
    # the title ("SUNNYSIDE UP - SUNNYSIDE UP", "QUARTER CELTIC BREWPUB -
    # QUARTER CELTIC KITCHEN").
    return (
        next_name == title_name
        or next_name.startswith(title_name + " - ")
        or title_name.startswith(next_name + " - ")
    )


def tag_detail_lines(lines: list[tuple[int, str]]) -> list[tuple[str, int, object]]:
    """Tag each detail-section line by role.

    The "type" line between a header and its Date line isn't reliably
    "<program type> Class <letter>" — it can be an arbitrary label like
    "Catering Class C" or bare "Warehouse" with no class letter at all
    (program types are open-ended per the handoff). So HEADER/CLASS aren't
    detected by matching the type line's content; they're detected
    structurally: a header line is always exactly 2 lines before a Date
    line (or 1 line before, if a block ever omits the type line).
    """
    tagged: list[tuple[str, int, object]] = []
    n = len(lines)
    i = 0
    while i < n:
        page, text = lines[i]

        m = DATE_RE.match(text)
        if m:
            tagged.append(("DATE", page, m.groups()))
            i += 1
            continue
        m = VIOLATION_RE.match(text)
        if m:
            tagged.append(("VIOLATION", page, m.group(1)))
            i += 1
            continue
        # A bare "•", or a bullet with no letters after it ("• 3][" in the
        # 2026-09-20 report), is a stray PDF artifact, not a violation item.
        if text.strip() == "•" or (BULLET_RE.match(text) and not re.search(r"[A-Za-z]", text)):
            i += 1
            continue
        m = BULLET_RE.match(text)
        if m:
            tagged.append(("BULLET", page, m.group(1)))
            i += 1
            continue
        if i + 1 < n and _title_line_is_skip(text, lines[i + 1][1]):
            tagged.append(("SKIP", page, text))
            i += 1
            continue
        if i + 1 < n and DATE_RE.match(lines[i + 1][1]):
            tagged.append(("HEADER", page, text))
            i += 1
            continue
        if i + 2 < n and DATE_RE.match(lines[i + 2][1]) and not DATE_RE.match(lines[i + 1][1]):
            tagged.append(("HEADER", page, text))
            tagged.append(("CLASS", lines[i + 1][0], lines[i + 1][1]))
            i += 2
            continue
        tagged.append(("BODY", page, text))
        i += 1
    return tagged


def resolve_establishment_name(detail_name: str, known_names: set[str]) -> tuple[str, str | None]:
    """Map a detail header's name (which may include a venue suffix) back to
    the base establishment name known from the summary (quirk #6).

    Compared by `name_key`, so spelling drift between the two sections
    ("DENNYS" vs "DENNY'S") still resolves; the summary's spelling is
    returned as the canonical name."""
    by_key = {name_key(n): n for n in known_names}
    if name_key(detail_name) in by_key:
        return by_key[name_key(detail_name)], None
    segments = detail_name.split(" - ")
    for cut in range(len(segments) - 1, 0, -1):
        candidate = name_key(" - ".join(segments[:cut]))
        if candidate in by_key:
            return by_key[candidate], " - ".join(segments[cut:])
    return detail_name, None


def build_inspection_body(body: list[tuple[str, int, object]]) -> tuple[list[Violation], str | None, bool | None]:
    violations: list[Violation] = []
    notes_parts: list[str] = []
    complaint_substantiated: bool | None = None

    cat: str | None = None
    item: str | None = None
    code_lines: list[str] = []
    observed_lines: list[str] = []
    mode: str | None = None  # None | 'code' | 'observed'
    awaiting_complaint_line = False

    def flush_violation() -> None:
        nonlocal item, code_lines, observed_lines
        if item is not None:
            observed = " ".join(observed_lines).strip()
            code_text = " ".join(code_lines).strip()
            corrected = "corrected on site" in (code_text + " " + observed).lower()
            violations.append(Violation(
                category=cat or "",
                item=item,
                code_text=code_text,
                observed=observed,
                corrected_on_site=corrected,
            ))
        item = None
        code_lines = []
        observed_lines = []

    # Some older detail blocks (week of 2025-10-05) have "Violation:" lines
    # but no "•" bullets. An item is then a bare or "-"-prefixed line: the
    # first line of the body or after its "Violation:" line, or, once the
    # previous item's Observed text has started, either a "-" line (the
    # item, with its "-" code paragraph after it) or a plain line followed
    # by a single "-" code paragraph. Blocks with bullets, and bullet-free
    # CAC notes (no "Violation:" lines), are unaffected.
    bulletless = not any(t == "BULLET" for t, _, _ in body) and any(t == "VIOLATION" for t, _, _ in body)

    def is_dash_line(k: int) -> bool:
        return k < len(body) and body[k][0] == "BODY" and str(body[k][2]).startswith("-")

    def starts_bulletless_item(k: int) -> bool:
        if item is None:
            return True
        if mode != "observed":
            return False
        return is_dash_line(k) or (is_dash_line(k + 1) and not is_dash_line(k + 2))

    for idx, (tag, _page, payload) in enumerate(body):
        if tag == "VIOLATION":
            flush_violation()
            cat = payload  # type: ignore[assignment]
            mode = None
            awaiting_complaint_line = cat.strip().lower() == "result of a complaint"
            continue
        if tag == "BULLET":
            flush_violation()
            item = payload  # type: ignore[assignment]
            mode = None
            continue

        text = payload  # type: ignore[assignment]
        low = text.lower()

        if awaiting_complaint_line and text.startswith("-"):
            if "unsubstantiated" in low:
                complaint_substantiated = False
            elif "substantiated" in low:
                complaint_substantiated = True
            awaiting_complaint_line = False
            item = None
            cat = None
            continue

        if bulletless and not awaiting_complaint_line and starts_bulletless_item(idx):
            flush_violation()
            item = text.lstrip("- ").strip()
            mode = None
            continue

        if item is None or (cat is None and not bulletless):
            notes_parts.append(text)
            continue

        if mode == "observed":
            observed_lines.append(text)
            continue
        if text.startswith("Observed"):
            observed_lines.append(text)
            mode = "observed"
            continue
        code_lines.append(text.lstrip("- ").strip() if text.startswith("-") else text)
        mode = "code"

    flush_violation()
    notes = "\n".join(notes_parts).strip() or None
    return violations, notes, complaint_substantiated


def parse_detail(
    tagged: list[tuple[str, int, object]], known_names: set[str], problems: list[str]
) -> list[Inspection]:
    inspections: list[Inspection] = []
    current_header_name: str | None = None
    current_address: str | None = None
    current_class: str | None = None

    i = 0
    n = len(tagged)
    while i < n:
        tag, page, payload = tagged[i]

        if tag == "SKIP":
            i += 1
            continue
        if tag == "HEADER":
            current_header_name, current_address = split_name_address(payload)  # type: ignore[arg-type]
            current_class = None
            i += 1
            continue
        if tag == "CLASS":
            m = CLASS_LETTER_RE.search(payload)  # type: ignore[arg-type]
            current_class = m.group(1) if m else None
            i += 1
            continue
        if tag == "DATE":
            date_s, insp_id, result_s = payload  # type: ignore[misc]
            j = i + 1
            body: list[tuple[str, int, object]] = []
            while j < n and tagged[j][0] not in ("DATE", "HEADER", "SKIP"):
                body.append(tagged[j])
                j += 1

            if current_header_name is None:
                problems.append(f"Detail page {page}: inspection {insp_id} has no preceding header line")
                i = j
                continue

            # A name that doesn't resolve isn't reported here: the matcher
            # can still pair it by address + date + ID (a misspelling in one
            # section), and reports it if it can't.
            base_name, venue_name = resolve_establishment_name(current_header_name, known_names)

            violations, notes, complaint_substantiated = build_inspection_body(body)
            result = normalize_result(result_s, problems, f"Detail {insp_id} (page {page})")

            inspections.append(Inspection(
                establishment_name=base_name,
                address_raw=current_address or "",
                permit_number=None,
                program_type=None,
                date=parse_mdy_slash(date_s),
                inspection_id=insp_id,
                inspection_type="",
                result=result or "",
                pdf_page=page,
                class_=current_class,
                venue_name=venue_name,
                complaint_substantiated=complaint_substantiated,
                notes=notes,
                violations=violations,
                in_detail=True,
            ))
            i = j
            continue

        # VIOLATION/BULLET/BODY encountered outside any DATE block's body span
        problems.append(f"Detail page {page}: stray {tag} line outside any inspection block: {payload!r}")
        i += 1

    return inspections


# --------------------------------------------------------------------------
# Matching summary rows to detail blocks (quirk #4, #5)
# --------------------------------------------------------------------------

def match_summary_and_detail(
    summary_rows: list[Inspection], detail_rows: list[Inspection], problems: list[str], match_log: list[str]
) -> list[Inspection]:
    """Match each summary row to its detail block (quirk #4/#5).

    Every plausible (summary row, detail block) pair is scored and pairs
    are taken best-first; see `score`. A fallback match is expected to happen occasionally — the
    source PDF's own summary/detail page or ID numbers sometimes disagree —
    so a resolved fallback match goes to `match_log` (informational), not
    `problems` (which gates publishing per section 2e). Only an inspection
    that can't be matched at all is a `problems` entry.
    """
    def strip_year(x: str) -> str:
        return re.sub(r"-\d{4}$", "", x)

    def same_place_and_id(s: Inspection, d: Inspection) -> bool:
        # Prefix, not equality: a detail header's address can wrap so its
        # tail lands on the class line ("10200 CORRALES RD" / "NW Food
        # Establishment Class C"). The exact inspection ID keeps this safe.
        s_addr, d_addr = normalize_address(s.address_raw), normalize_address(d.address_raw)
        return (
            d.inspection_id == s.inspection_id
            and bool(s_addr) and bool(d_addr)
            and (s_addr.startswith(d_addr) or d_addr.startswith(s_addr))
        )

    def similar_name_and_id(s: Inspection, d: Inspection) -> bool:
        # Covers a name reworded in one section *and* an address that
        # doesn't prefix-match ("Horizon Bagels & Cafe LLC" / "4016 Louisiana
        # Blvd NE, Suite D" vs "HORIZON BAGELS AND CAFE" / "4016 LOUISIANA
        # BLVD NE, D"). The exact inspection ID keeps this safe; the ratio
        # floor keeps unrelated names from riding on a shared/garbled ID.
        return d.inspection_id == s.inspection_id and SequenceMatcher(
            None, name_key(s.establishment_name), name_key(d.establishment_name)
        ).ratio() >= NAME_SIMILARITY_MIN

    def score(s: Inspection, d: Inspection) -> int | None:
        """Higher is a better candidate match for summary row `s`. None means
        not a candidate at all: name (by `name_key`) and date must agree,
        unless the inspection ID agrees exactly and either the address also
        agrees or the names are similar. Those exceptions cover the source
        PDF misspelling or rewording a name ("Chispita's" vs "Chipeta's") or
        printing a different date in one section."""
        same_name = name_key(d.establishment_name) == name_key(s.establishment_name)
        if (
            not (same_name and d.date == s.date)
            and not same_place_and_id(s, d)
            and not similar_name_and_id(s, d)
        ):
            return None
        sc = 0
        if d.inspection_id == s.inspection_id:
            sc += 100
        elif strip_year(d.inspection_id) == strip_year(s.inspection_id):
            sc += 40
        if d.date == s.date:
            sc += 20
        if d.result == s.result:
            sc += 10
        if s.pdf_page is not None and d.pdf_page == s.pdf_page:
            sc += 5
        return sc

    # Same establishment+date can have several inspections (multiple
    # permits, or a routine + CAC on the same day), so every candidate pair
    # is scored and pairs are taken best-first across the whole report.
    # Assigning greedily in summary order instead lets an early row take a
    # weak candidate that a later row matches exactly (e.g. a CAC summary row
    # taking the routine inspection's detail block when the CAC's own detail
    # block is missing from the source PDF).
    candidates = sorted(
        (
            (-sc, si, di)
            for si, s in enumerate(summary_rows)
            for di, d in enumerate(detail_rows)
            if (sc := score(s, d)) is not None
        ),
    )
    pairs: dict[int, int] = {}
    used_detail: set[int] = set()
    for _neg_sc, si, di in candidates:
        if si in pairs or di in used_detail:
            continue
        pairs[si] = di
        used_detail.add(di)

    merged: list[Inspection] = []
    for si, s in enumerate(summary_rows):
        if si not in pairs:
            problems.append(
                f"{s.establishment_name} {s.inspection_id} ({s.date}, {s.result}, Pg.{s.pdf_page}): "
                f"no matching detail block found"
            )
            merged.append(s)
            continue
        d = detail_rows[pairs[si]]

        if name_key(d.establishment_name) != name_key(s.establishment_name):
            match_log.append(
                f"{s.inspection_id} ({s.date}): summary/detail establishment name disagree "
                f"(summary {s.establishment_name!r} vs detail {d.establishment_name!r}); matched on "
                f"inspection ID, keeping summary name"
            )
        if d.date != s.date:
            match_log.append(
                f"{s.establishment_name} {s.inspection_id}: summary/detail date disagree "
                f"(summary {s.date} vs detail {d.date}); matched on inspection ID, keeping summary date"
            )
        if d.inspection_id != s.inspection_id:
            match_log.append(
                f"{s.establishment_name} ({s.date}, Pg.{s.pdf_page}): summary/detail inspection ID "
                f"disagree (summary {s.inspection_id!r} vs detail {d.inspection_id!r}); keeping summary ID"
            )
        if s.pdf_page is None:
            s.pdf_page = d.pdf_page
        elif d.pdf_page != s.pdf_page:
            match_log.append(
                f"{s.establishment_name} {s.inspection_id} ({s.date}): page mismatch "
                f"(summary Pg.{s.pdf_page} vs detail Pg.{d.pdf_page})"
            )

        s.class_ = d.class_
        s.venue_name = d.venue_name
        s.complaint_substantiated = d.complaint_substantiated
        s.notes = d.notes
        s.violations = d.violations
        s.in_detail = True
        # Detail pdf_page is the authoritative "which page has the write-up"
        # value; keep the summary's inspection_type since detail headers
        # don't carry it.
        merged.append(s)

    for di, d in enumerate(detail_rows):
        if di in used_detail:
            continue
        problems.append(
            f"{d.establishment_name} {d.inspection_id} ({d.date}, {d.result}, Pg.{d.pdf_page}): "
            f"detail block with no matching summary row"
        )
        d.inspection_type = d.inspection_type or "(unknown, no summary match)"
        merged.append(d)

    return merged


# --------------------------------------------------------------------------
# Validation (2e)
# --------------------------------------------------------------------------

def validate(header: ReportHeader, inspections: list[Inspection], problems: list[str]) -> None:
    window_start = header.week_start - timedelta(days=3)
    window_end = header.week_end + timedelta(days=14)
    for insp in inspections:
        if not (window_start <= insp.date <= window_end):
            problems.append(
                f"{insp.establishment_name} {insp.inspection_id}: date {insp.date} is outside the "
                f"expected report window ({window_start}..{window_end})"
            )
        if insp.result not in VALID_RESULTS:
            problems.append(f"{insp.establishment_name} {insp.inspection_id}: invalid result {insp.result!r}")
        # Unmatched summary/detail rows are already reported by
        # match_summary_and_detail with more context (page/result); no need
        # to report the in_summary/in_detail flags again here.


# --------------------------------------------------------------------------
# Top-level entry point
# --------------------------------------------------------------------------

def parse_pdf(pdf_path: str | Path) -> ParsedReport:
    lines = extract_lines(pdf_path)
    header = parse_header(lines)
    match_log: list[str] = []
    marker_idx = find_summary_end(lines, match_log)
    summary_start = find_summary_start(lines, marker_idx)
    detail_start = find_detail_start(lines, marker_idx)

    summary_lines = lines[summary_start:marker_idx]
    detail_lines = lines[detail_start:]

    establishments, permits, summary_rows, problems = parse_summary(summary_lines)
    tagged_detail = tag_detail_lines(detail_lines)
    detail_rows = parse_detail(tagged_detail, {e.name for e in establishments.values()}, problems)
    inspections = match_summary_and_detail(summary_rows, detail_rows, problems, match_log)
    validate(header, inspections, problems)

    return ParsedReport(header, establishments, permits, inspections, problems, match_log)


# --------------------------------------------------------------------------
# CSV / JSON export for manual review
# --------------------------------------------------------------------------

CSV_COLUMNS = [
    "establishment_name", "venue_name", "address_raw", "permit_number", "program_type",
    "date", "inspection_id", "inspection_type", "result", "class", "pdf_page",
    "complaint_substantiated", "notes",
    "violation_category", "violation_item", "observed", "corrected_on_site", "code_text",
]


def write_csv(report: ParsedReport, out_path: str | Path) -> None:
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for insp in report.inspections:
            base_row = {
                "establishment_name": insp.establishment_name,
                "venue_name": insp.venue_name or "",
                "address_raw": insp.address_raw,
                "permit_number": insp.permit_number or "",
                "program_type": insp.program_type or "",
                "date": insp.date.isoformat(),
                "inspection_id": insp.inspection_id,
                "inspection_type": insp.inspection_type,
                "result": insp.result,
                "class": insp.class_ or "",
                "pdf_page": insp.pdf_page,
                "complaint_substantiated": "" if insp.complaint_substantiated is None else insp.complaint_substantiated,
                "notes": insp.notes or "",
            }
            if not insp.violations:
                writer.writerow({**base_row, "violation_category": "", "violation_item": "", "observed": "", "corrected_on_site": "", "code_text": ""})
            for v in insp.violations:
                writer.writerow({
                    **base_row,
                    "violation_category": v.category,
                    "violation_item": v.item,
                    "observed": v.observed,
                    "corrected_on_site": v.corrected_on_site,
                    "code_text": v.code_text,
                })


def _json_default(obj):
    if isinstance(obj, date):
        return obj.isoformat()
    raise TypeError(f"Not JSON serializable: {obj!r}")


def write_parse_report(report: ParsedReport, out_path: str | Path) -> None:
    data = {
        "header": asdict(report.header),
        "num_establishments": len(report.establishments),
        "num_permits": len(report.permits),
        "num_inspections": len(report.inspections),
        "num_violations": sum(len(i.violations) for i in report.inspections),
        "problems": report.problems,
        "match_log": report.match_log,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=_json_default)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pdf_path")
    ap.add_argument("--csv-out", help="Write all inspections+violations to this CSV path")
    ap.add_argument("--json-out", help="Write a parse_report.json (counts + problems) to this path")
    args = ap.parse_args(argv)

    report = parse_pdf(args.pdf_path)

    print(f"Week: {report.header.week_start} to {report.header.week_end} (amended_on={report.header.amended_on})")
    print(f"Establishments: {len(report.establishments)}")
    print(f"Permits: {len(report.permits)}")
    print(f"Inspections: {len(report.inspections)}")
    print(f"Violations: {sum(len(i.violations) for i in report.inspections)}")
    print(f"Problems: {len(report.problems)}")
    for p in report.problems:
        print(f"  - {p}")
    print(f"Match log (informational, non-blocking): {len(report.match_log)}")
    for p in report.match_log:
        print(f"  - {p}")

    if args.csv_out:
        write_csv(report, args.csv_out)
        print(f"Wrote {args.csv_out}")
    if args.json_out:
        write_parse_report(report, args.json_out)
        print(f"Wrote {args.json_out}")

    return 1 if report.problems else 0


if __name__ == "__main__":
    sys.exit(main())
