"""Text normalization helpers shared by the parser.

The PDF is extracted as plain text (see parse.py) and is full of small
rendering quirks: en/em dashes used inconsistently, smart quotes, a
replacement character where an apostrophe should be, and page footers
injected mid-paragraph. These helpers clean that up before any regex
matching happens, so the parser itself can assume plain ASCII hyphens and
quotes.
"""
from __future__ import annotations

import re

# Every dash-like character the source PDF uses, mapped to a plain hyphen.
_DASH_CHARS = "‐‑‒–—―−"

# pdfplumber renders some apostrophes in this document as the Unicode
# replacement character (U+FFFD) rather than an actual apostrophe glyph.
# Every observed instance ("establishment's", "John's", "PAPA JOHNS'") is a
# possessive/contraction apostrophe, so we normalize it to one. See NOTES.md.
_APOSTROPHE_CHARS = "‘’ʼ�"

_QUOTE_CHARS = "“”"

# Stray glyph seen mid-sentence (e.g. "cooled□") from an unmapped bullet
# or control character in the source font. Dropped rather than translated.
_STRAY_GLYPHS = "□"

PAGE_FOOTER_RE = re.compile(r"^Page \d+ of \d+$")


def normalize_text(text: str) -> str:
    """Normalize dash/quote/apostrophe variants and drop stray glyphs."""
    if not text:
        return text
    for ch in _DASH_CHARS:
        text = text.replace(ch, "-")
    for ch in _APOSTROPHE_CHARS:
        text = text.replace(ch, "'")
    for ch in _QUOTE_CHARS:
        text = text.replace(ch, '"')
    for ch in _STRAY_GLYPHS:
        text = text.replace(ch, "")
    return text


def split_name_address(line: str) -> tuple[str, str]:
    """Split "NAME - ADDRESS" at the last hyphen followed by a street number.

    Handles names that themselves contain " - " (e.g. "ISOTOPES PARK -
    OVATIONS - 1601 AVENIDA CESAR CHAVEZ SE") by always preferring the
    right-most hyphen whose following text starts with a digit, and
    tolerates a missing space before the hyphen (e.g. "Jimmy John's-
    10260 Coors Bypass NW").

    A hyphen inside a trailing unit ("5901 WYOMING BLVD NE, P-12",
    "4770 MONTGOMERY BLVD NE, B-121") is also followed by a digit, so a
    hyphen only counts when what follows looks like a street address: a
    number and then a word ("5901 WYOMING", "10260 Coors"). A bare unit
    number ("12", "121", "3") never does. Only if no hyphen qualifies does
    the looser "followed by any digit" rule apply.
    """
    best = None
    loose = None
    for m in re.finditer(r"-", line):
        after = line[m.end():].lstrip()
        if re.match(r"^\d+[A-Z]?\s+[A-Z0-9]", after, re.IGNORECASE):
            best = m
        elif re.match(r"^\d", after):
            loose = m
    if best is None:
        best = loose
    if best is not None:
        name = line[: best.start()].strip()
        address = line[best.end():].strip()
        return name, address
    idx = line.rfind("-")
    if idx != -1:
        return line[:idx].strip(), line[idx + 1:].strip()
    return line.strip(), ""


def name_key(name: str) -> str:
    """Comparison key for an establishment name.

    The summary and detail sections of the same report don't always spell a
    name identically ("CHURCHS CHICKEN" vs "CHURCH'S CHICKEN", "Little
    Anitas" vs "Little Anita's"), so names are matched on this key rather
    than exact text: case-folded, apostrophes dropped, and any other run of
    punctuation/whitespace collapsed to a single space.
    """
    key = name.lower().replace("'", "")
    return re.sub(r"[^0-9a-z]+", " ", key).strip()


def normalize_address(address_raw: str) -> str:
    """Uppercase/trim an address for use as a cache/dedup key.

    This intentionally does NOT try to split out a unit number — Phase 3
    (geocoding) owns that decision, since the Census geocoder's handling of
    unit numbers determines how much normalization is actually useful.
    """
    return re.sub(r"\s+", " ", address_raw).strip().upper()
