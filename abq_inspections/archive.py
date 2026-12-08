"""The PDF archive is the project's source of truth.

`archive/*.pdf` holds every weekly report fetch.py has saved (named
`<week_start>_v<n>.pdf`, n counting amended re-releases of the same week),
and `archive/backfill/*.pdf` holds past weeks recovered after the fact (see
`archive/backfill/sources.csv`). Everything else (the SQLite DB, the site's
data files) is rebuilt from these files by build.py.

`archive/manifest.csv` records when fetch.py saved each top-level file and
its hash, since that provenance can't be recovered from the PDF itself.
"""
from __future__ import annotations

import csv
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ARCHIVE_DIR = REPO_ROOT / "archive"
MANIFEST_NAME = "manifest.csv"
MANIFEST_FIELDS = ["file", "week_start", "week_end", "amended_on", "sha256", "fetched_at"]

_VERSIONED = re.compile(r"^(\d{4}-\d{2}-\d{2})_v(\d+)\.pdf$")
_BACKFILL = re.compile(r"^(\d{4}-\d{2}-\d{2})_[\w-]+\.pdf$")


@dataclass(frozen=True)
class ArchivedPdf:
    path: Path
    rel_path: str  # posix path relative to the archive dir's parent, e.g. "archive/2026-09-13_v1.pdf"
    week_start: str  # from the filename; the parsed header is authoritative
    version: int  # 0 for backfill files, so a live fetch of the same week sorts after them

    @property
    def sort_key(self) -> tuple[str, int, str]:
        return (self.week_start, self.version, self.rel_path)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def list_pdfs(archive_dir: Path = DEFAULT_ARCHIVE_DIR) -> list[ArchivedPdf]:
    """Every parseable-format archived PDF (top level + backfill), oldest
    week first and, within a week, in release order. `archive/unparsable/`
    (pre-Oct-2025 format) is deliberately not included."""
    base = archive_dir.parent
    found: list[ArchivedPdf] = []
    for p in archive_dir.glob("*.pdf"):
        m = _VERSIONED.match(p.name)
        if m:
            found.append(ArchivedPdf(p, p.relative_to(base).as_posix(), m.group(1), int(m.group(2))))
    for p in (archive_dir / "backfill").glob("*.pdf"):
        m = _BACKFILL.match(p.name)
        if m:
            found.append(ArchivedPdf(p, p.relative_to(base).as_posix(), m.group(1), 0))
    return sorted(found, key=lambda a: a.sort_key)


def next_version(archive_dir: Path, week_start: str) -> int:
    versions = [
        int(m.group(2))
        for p in archive_dir.glob(f"{week_start}_v*.pdf")
        if (m := _VERSIONED.match(p.name))
    ]
    return max(versions, default=0) + 1


def read_manifest(archive_dir: Path = DEFAULT_ARCHIVE_DIR) -> list[dict]:
    path = archive_dir / MANIFEST_NAME
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_manifest(archive_dir: Path, row: dict) -> None:
    path = archive_dir / MANIFEST_NAME
    new_file = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=MANIFEST_FIELDS, lineterminator="\n")
        if new_file:
            w.writeheader()
        w.writerow({k: row.get(k) or "" for k in MANIFEST_FIELDS})


def known_hashes(archive_dir: Path = DEFAULT_ARCHIVE_DIR) -> set[str]:
    """Hashes of every archived PDF. Manifest hashes are trusted for the
    files they list; anything else is hashed from disk."""
    hashes: set[str] = set()
    listed = {}
    for row in read_manifest(archive_dir):
        listed[row["file"]] = row["sha256"]
    for pdf in archive_dir.rglob("*.pdf"):
        name = pdf.relative_to(archive_dir).as_posix()
        hashes.add(listed.get(name) or sha256_file(pdf))
    return hashes
