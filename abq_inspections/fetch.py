"""Download the weekly CHPD inspection PDF and archive it if it's new.

The city overwrites the PDF at a fixed URL every week and keeps no history,
so this is our only chance to archive each version. Run at most a couple of
times a day (the workflow's cron schedule owns that cadence, not this script).

"New" means its sha256 matches no PDF already in the archive. Each saved
file gets a row in archive/manifest.csv; the DB and site data are rebuilt
from the archive by build.py, so this script never touches the DB.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

from .archive import DEFAULT_ARCHIVE_DIR, REPO_ROOT, append_manifest, known_hashes, next_version
from .parse import extract_lines, parse_header

URL = "https://www.cabq.gov/environmentalhealth/documents/chpd_main_inspection_report.pdf"


def user_agent() -> str:
    """Identify the client politely. A contact is only included if
    ABQ_CONTACT is set in the environment (never hard-coded: the repo is public)."""
    contact = os.environ.get("ABQ_CONTACT", "").strip()
    ua = "ABQInspectionMap/0.2 (non-commercial public-records archive"
    return ua + (f"; contact: {contact})" if contact else ")")


def download(url: str = URL, timeout: int = 60) -> bytes:
    resp = requests.get(url, headers={"User-Agent": user_agent()}, timeout=timeout)
    resp.raise_for_status()
    return resp.content


def fetch(archive_dir: Path = DEFAULT_ARCHIVE_DIR, url: str = URL) -> Path | None:
    """Download the PDF; if its content matches no archived PDF, save it as
    `<week_start>_v<n>.pdf` and record it in the manifest. Returns the new
    file's path, or None if nothing changed."""
    content = download(url)
    sha256 = hashlib.sha256(content).hexdigest()

    archive_dir.mkdir(parents=True, exist_ok=True)
    if sha256 in known_hashes(archive_dir):
        print("No change since last fetch (sha256 matches an archived version).")
        return None

    tmp_path = archive_dir / "_download.tmp.pdf"
    tmp_path.write_bytes(content)
    try:
        header = parse_header(extract_lines(tmp_path))
    finally:
        tmp_path.unlink(missing_ok=True)

    week_start = header.week_start.isoformat()
    out_path = archive_dir / f"{week_start}_v{next_version(archive_dir, week_start)}.pdf"
    out_path.write_bytes(content)
    append_manifest(archive_dir, {
        "file": out_path.name,
        "week_start": week_start,
        "week_end": header.week_end.isoformat(),
        "amended_on": header.amended_on.isoformat() if header.amended_on else "",
        "sha256": sha256,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    print(f"New report version archived: {out_path}")
    if header.amended_on:
        print(f"  (amended on {header.amended_on})")
    return out_path


def _write_github_output(new_path: Path | None) -> None:
    """Write `changed`/`path` step outputs for the workflow to branch on, if
    running under GitHub Actions (GITHUB_OUTPUT is set). No-op otherwise."""
    gh_output = os.environ.get("GITHUB_OUTPUT")
    if not gh_output:
        return
    with open(gh_output, "a", encoding="utf-8") as f:
        if new_path is None:
            f.write("changed=false\n")
        else:
            try:
                rel = new_path.relative_to(REPO_ROOT).as_posix()
            except ValueError:
                rel = new_path.as_posix()
            f.write("changed=true\n")
            f.write(f"path={rel}\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR)
    ap.add_argument("--url", default=URL)
    args = ap.parse_args(argv)

    new_path = fetch(archive_dir=args.archive_dir, url=args.url)
    _write_github_output(new_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
