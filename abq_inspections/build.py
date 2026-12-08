"""Rebuild everything from the PDF archive and assemble the deployable site.

    python -m abq_inspections.build              # full rebuild into dist/
    python -m abq_inspections.build --site-only  # just recopy site/ (front-end edits)
    python -m abq_inspections.serve              # preview dist/ at http://localhost:8000

Steps:
 1. Parse every PDF in archive/ and archive/backfill/, oldest week first
    (parses are cached in build/parse-cache/, keyed by file hash + parser
    source, so only new PDFs or parser changes cost a re-parse).
 2. A PDF whose parse reports validation problems is skipped, never
    published; its parse report goes to build/parse-reports/. Every other
    PDF is ingested into a fresh SQLite DB (build/inspections.sqlite). An
    amended re-release of a week replaces the earlier version's rows.
 3. Write the site: static files from site/, data files, CSV downloads,
    the Atom feed, the DB itself, and the archived PDFs the data links to.

Under GitHub Actions, pass --check-pdf <newly fetched pdf> to get step
outputs saying whether that file made it in (new_pdf_ok=true/false).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pickle
import shutil
import sqlite3
import sys
from pathlib import Path

from . import db, export
from .archive import DEFAULT_ARCHIVE_DIR, REPO_ROOT, ArchivedPdf, list_pdfs, read_manifest, sha256_file
from .parse import ParsedReport, parse_pdf, write_parse_report

DEFAULT_OUT_DIR = REPO_ROOT / "dist"
DEFAULT_WORK_DIR = REPO_ROOT / "build"
SITE_SRC = REPO_ROOT / "site"
PACKAGE_DIR = Path(__file__).resolve().parent


def parser_fingerprint() -> str:
    """Changes whenever the parser's source does, invalidating cached parses."""
    h = hashlib.sha256()
    for name in ("parse.py", "textutils.py"):
        h.update((PACKAGE_DIR / name).read_bytes())
    return h.hexdigest()[:16]


def parse_cached(pdf: Path, sha: str, cache_dir: Path | None) -> ParsedReport:
    if cache_dir is None:
        return parse_pdf(pdf)
    cache_file = cache_dir / f"{sha[:24]}-{parser_fingerprint()}.pickle"
    if cache_file.exists():
        try:
            with open(cache_file, "rb") as f:
                return pickle.load(f)
        except Exception:
            cache_file.unlink(missing_ok=True)
    report = parse_pdf(pdf)
    cache_dir.mkdir(parents=True, exist_ok=True)
    with open(cache_file, "wb") as f:
        pickle.dump(report, f)
    return report


def rebuild_db(
    pdfs: list[ArchivedPdf],
    db_path: Path,
    work_dir: Path,
    *,
    use_cache: bool = True,
    manifest: dict[str, dict] | None = None,
    log=print,
) -> tuple[sqlite3.Connection, list[ArchivedPdf], list[dict]]:
    """Fresh DB from `pdfs`. Returns (conn, ingested pdfs, skipped report dicts)."""
    if db_path.exists():
        db_path.unlink()
    conn = db.get_connection(db_path)
    db.init_schema(conn)
    manifest = manifest or {}
    cache_dir = work_dir / "parse-cache" if use_cache else None
    reports_dir = work_dir / "parse-reports"

    parsed: list[tuple[ArchivedPdf, str, ParsedReport]] = []
    skipped: list[dict] = []
    seen: set[str] = set()
    for pdf in pdfs:
        sha = sha256_file(pdf.path)
        if sha in seen:  # byte-identical copy (e.g. a backfill of a week also fetched live)
            log(f"  dup  {pdf.rel_path}: identical to an earlier file, ignored")
            continue
        seen.add(sha)
        report = parse_cached(pdf.path, sha, cache_dir)
        if report.problems:
            reports_dir.mkdir(parents=True, exist_ok=True)
            report_path = reports_dir / (pdf.path.stem + ".parse_report.json")
            write_parse_report(report, report_path)
            skipped.append({
                "file": pdf.rel_path,
                "num_problems": len(report.problems),
                "parse_report": report_path.relative_to(work_dir.parent).as_posix()
                if work_dir.parent in report_path.parents else report_path.as_posix(),
            })
            log(f"  SKIP {pdf.rel_path}: {len(report.problems)} validation problem(s), see {report_path}")
            continue
        parsed.append((pdf, sha, report))

    # The parsed header, not the filename, decides the week; release order
    # within a week is the archive order (backfill, then v1, v2, ...).
    parsed.sort(key=lambda t: (t[2].header.week_start.isoformat(), t[0].version, t[0].rel_path))
    ingested = []
    for pdf, sha, report in parsed:
        h = report.header
        version_id = db.insert_report_version(
            conn,
            week_start=h.week_start.isoformat(),
            week_end=h.week_end.isoformat(),
            amended_on=h.amended_on.isoformat() if h.amended_on else None,
            sha256=sha,
            fetched_at=(manifest.get(pdf.path.name) or {}).get("fetched_at") or "",
            pdf_path=pdf.rel_path,
        )
        export.ingest(report, version_id, conn)
        conn.commit()
        ingested.append(pdf)
        log(f"  ok   {pdf.rel_path}: {len(report.inspections)} inspections")
    return conn, ingested, skipped


def unpublished_places(conn) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT e.name, e.address_raw FROM establishments e "
        "JOIN permits p ON p.establishment_id = e.id "
        "JOIN inspections i ON i.permit_number = p.permit_number "
        "WHERE e.lat IS NULL ORDER BY e.name"
    ).fetchall()
    return [f"{name} ({addr})" for name, addr in rows]


def copy_static(out_dir: Path, base_url: str = "") -> None:
    """site/ -> out_dir, leaving generated data/ alone. In .html files,
    {{SITE_URL}} becomes the absolute site URL (with trailing slash) for
    things that need one (og:image, the 404 page's links), or "./" when
    no base URL is known (local builds)."""
    site_url = base_url.rstrip("/") + "/" if base_url else "./"
    for src in SITE_SRC.rglob("*"):
        rel = src.relative_to(SITE_SRC)
        if rel.parts and rel.parts[0] == "data":
            continue  # legacy location of generated data; never source
        dst = out_dir / rel
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        elif src.suffix == ".html":
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(src.read_text(encoding="utf-8").replace("{{SITE_URL}}", site_url), encoding="utf-8")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)


def _write_github_output(values: dict[str, str]) -> None:
    gh_output = os.environ.get("GITHUB_OUTPUT")
    if not gh_output:
        return
    with open(gh_output, "a", encoding="utf-8") as f:
        for k, v in values.items():
            f.write(f"{k}={v}\n")


def build(
    *,
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    out_dir: Path = DEFAULT_OUT_DIR,
    work_dir: Path = DEFAULT_WORK_DIR,
    base_url: str = "",
    use_cache: bool = True,
    log=print,
) -> dict:
    """Full rebuild. Returns latest.json's contents plus an `_ingested` list."""
    pdfs = list_pdfs(archive_dir)
    if not pdfs:
        raise SystemExit(f"No archived PDFs found under {archive_dir}")
    manifest = {row["file"]: row for row in read_manifest(archive_dir)}

    work_dir.mkdir(parents=True, exist_ok=True)
    db_path = work_dir / "inspections.sqlite"
    log(f"Rebuilding DB from {len(pdfs)} archived PDF(s)...")
    conn, ingested, skipped = rebuild_db(pdfs, db_path, work_dir, use_cache=use_cache, manifest=manifest, log=log)
    if not ingested:
        raise SystemExit("Every archived PDF failed validation; nothing to publish.")

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    copy_static(out_dir, base_url)
    latest = export.write_site_data(
        conn, out_dir,
        unpublished=unpublished_places(conn),
        skipped_reports=[{"file": s["file"], "num_problems": s["num_problems"]} for s in skipped],
        base_url=base_url,
    )
    conn.close()
    shutil.copy2(db_path, out_dir / "downloads" / "inspections.sqlite")

    for pdf in ingested:  # only PDFs the data actually links to
        dst = out_dir / pdf.rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pdf.path, dst)

    log(
        f"Built {out_dir}: {latest['num_establishments_total']} establishments "
        f"({latest['num_establishments_published']} mapped), {latest['num_inspections']} inspections, "
        f"{len(ingested)} report(s) in, {len(skipped)} skipped. Newest week: {latest['week_start']}."
    )
    latest["_ingested"] = [p.rel_path for p in ingested]
    latest["_skipped"] = skipped
    return latest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    ap.add_argument("--base-url", default=os.environ.get("ABQ_SITE_URL", ""),
                    help="Absolute site URL, used for links in feed.xml (default: $ABQ_SITE_URL)")
    ap.add_argument("--no-cache", action="store_true", help="Re-parse every PDF")
    ap.add_argument("--site-only", action="store_true",
                    help="Only recopy site/ into an existing build (fast front-end iteration)")
    ap.add_argument("--check-pdf", help="Report (as GitHub step outputs) whether this archived PDF was published")
    args = ap.parse_args(argv)

    if args.site_only:
        if not (args.out / "data" / "index.json").exists():
            print(f"No existing build in {args.out}; run a full build first.", file=sys.stderr)
            return 1
        copy_static(args.out, args.base_url)
        print(f"Recopied site/ into {args.out}")
        return 0

    latest = build(
        archive_dir=args.archive_dir, out_dir=args.out, work_dir=args.work_dir,
        base_url=args.base_url, use_cache=not args.no_cache,
    )

    if args.check_pdf:
        target = Path(args.check_pdf).as_posix()
        failed = [s for s in latest["_skipped"] if s["file"] == target or target.endswith("/" + s["file"])]
        outputs = {"new_pdf_ok": "false" if failed else "true"}
        if failed:
            outputs["parse_report"] = failed[0]["parse_report"]
            print(f"NOTE: {target} failed validation and was not published.")
        _write_github_output(outputs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
