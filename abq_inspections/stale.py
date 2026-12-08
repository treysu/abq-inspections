"""Exit non-zero if no new report has been archived for too long.

    python -m abq_inspections.stale [--max-days 14]

The city normally posts a new report weekly. A long gap means either the
city stopped (or moved the URL), or our fetch is silently broken; either
way someone should look. Measured from the newest `fetched_at` in
archive/manifest.csv, i.e. when we last saw a *new* PDF.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from .archive import DEFAULT_ARCHIVE_DIR, read_manifest


def last_new_report(archive_dir: Path) -> datetime | None:
    stamps = []
    for row in read_manifest(archive_dir):
        try:
            stamps.append(datetime.fromisoformat(row["fetched_at"]))
        except (KeyError, ValueError):
            continue
    return max(stamps, default=None)


def check(archive_dir: Path, max_days: int, now: datetime | None = None) -> tuple[bool, str]:
    now = now or datetime.now(timezone.utc)
    last = last_new_report(archive_dir)
    if last is None:
        return True, "No fetch has ever been recorded in archive/manifest.csv."
    age = (now - last).days
    if age > max_days:
        return True, (
            f"No new inspection report has been archived in {age} days (last: {last.date()}). "
            f"Check whether the city is still publishing to the same URL, and whether the fetch step is failing."
        )
    return False, f"Last new report archived {age} day(s) ago ({last.date()})."


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR)
    ap.add_argument("--max-days", type=int, default=14)
    args = ap.parse_args(argv)
    stale, msg = check(args.archive_dir, args.max_days)
    print(msg)
    gh_output = os.environ.get("GITHUB_OUTPUT")
    if gh_output:
        with open(gh_output, "a", encoding="utf-8") as f:
            f.write(f"stale={'true' if stale else 'false'}\n")
            f.write(f"message={msg}\n")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
