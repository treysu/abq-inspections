"""End-to-end tests for build.py: archive -> fresh DB -> dist/.

Parsing and geocoding are stubbed (the real fixture is parsed once per
module), so these run fast and offline."""
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from abq_inspections import archive, build, export, stale
from abq_inspections.parse import ParsedReport, ReportHeader, parse_pdf

from test_export import FIXTURE, _fake_geocode_addresses


@pytest.fixture(scope="module")
def fixture_report():
    return parse_pdf(FIXTURE)


def _broken(week_start=date(2026, 9, 20)):
    return ParsedReport(
        header=ReportHeader(week_start, week_start.replace(day=week_start.day + 6), None),
        establishments={}, permits={}, inspections=[], problems=["something is wrong"], match_log=[],
    )


@pytest.fixture
def setup(tmp_path, monkeypatch, fixture_report):
    """An archive with: the fixture week as v1 and an amended v2, plus a
    newer week whose PDF fails validation."""
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    (archive_dir / "2026-09-13_v1.pdf").write_bytes(b"week-13-original")
    (archive_dir / "2026-09-13_v2.pdf").write_bytes(b"week-13-amended")
    (archive_dir / "2026-09-20_v1.pdf").write_bytes(b"week-20-broken")
    archive.append_manifest(archive_dir, {"file": "2026-09-13_v2.pdf", "fetched_at": "2026-09-24T00:00:00+00:00"})

    def fake_parse(path):
        return _broken() if Path(path).name == "2026-09-20_v1.pdf" else fixture_report

    monkeypatch.setattr(build, "parse_pdf", fake_parse)
    monkeypatch.setattr(export, "geocode_addresses", _fake_geocode_addresses)
    return archive_dir, tmp_path / "dist", tmp_path / "work"


def test_build_produces_site(setup, fixture_report):
    archive_dir, out, work = setup
    latest = build.build(archive_dir=archive_dir, out_dir=out, work_dir=work, use_cache=False, log=lambda *a: None)

    for f in ("index.html", "app.js", "style.css", "data/index.json", "data/latest.json",
              "feed.xml", "downloads/inspections.csv", "downloads/inspections.sqlite"):
        assert (out / f).exists(), f
    # The amended v2 owns the week; v1 is superseded and the broken week is skipped.
    assert [r["pdf_path"] for r in latest["reports"]] == ["archive/2026-09-13_v2.pdf"]
    assert latest["num_inspections"] == len(fixture_report.inspections)
    assert latest["skipped_reports"] == [{"file": "archive/2026-09-20_v1.pdf", "num_problems": 1}]
    assert (work / "parse-reports" / "2026-09-20_v1.parse_report.json").exists()
    # Only PDFs that were ingested get deployed.
    assert sorted(p.name for p in (out / "archive").glob("*.pdf")) == ["2026-09-13_v1.pdf", "2026-09-13_v2.pdf"]


def test_rebuild_is_deterministic_and_clears_stale_output(setup):
    archive_dir, out, work = setup
    build.build(archive_dir=archive_dir, out_dir=out, work_dir=work, use_cache=False, log=lambda *a: None)
    (out / "leftover.txt").write_text("from an old build")
    first = json.loads((out / "data" / "index.json").read_text(encoding="utf-8"))
    build.build(archive_dir=archive_dir, out_dir=out, work_dir=work, use_cache=False, log=lambda *a: None)
    second = json.loads((out / "data" / "index.json").read_text(encoding="utf-8"))
    assert first["places"] == second["places"]
    assert not (out / "leftover.txt").exists()


def test_identical_files_are_ingested_once(setup):
    archive_dir, out, work = setup
    (archive_dir / "backfill").mkdir()
    (archive_dir / "backfill" / "2026-09-13_wayback.pdf").write_bytes(b"week-13-original")
    latest = build.build(archive_dir=archive_dir, out_dir=out, work_dir=work, use_cache=False, log=lambda *a: None)
    assert "archive/backfill/2026-09-13_wayback.pdf" in latest["_ingested"]
    assert "archive/2026-09-13_v1.pdf" not in latest["_ingested"]


def test_parse_cache_reused_until_parser_changes(setup, monkeypatch, fixture_report):
    archive_dir, out, work = setup
    calls = []
    monkeypatch.setattr(build, "parse_pdf", lambda p: calls.append(p) or fixture_report)
    pdf = archive_dir / "2026-09-13_v1.pdf"
    sha = archive.sha256_file(pdf)
    build.parse_cached(pdf, sha, work / "cache")
    build.parse_cached(pdf, sha, work / "cache")
    assert len(calls) == 1
    monkeypatch.setattr(build, "parser_fingerprint", lambda: "different")
    build.parse_cached(pdf, sha, work / "cache")
    assert len(calls) == 2


def test_check_pdf_reports_failed_new_file(setup, monkeypatch, tmp_path):
    archive_dir, out, work = setup
    gh_output = tmp_path / "gh_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_output))
    rc = build.main(["--archive-dir", str(archive_dir), "--out", str(out), "--work-dir", str(work),
                     "--no-cache", "--check-pdf", "archive/2026-09-20_v1.pdf"])
    assert rc == 0  # a bad new PDF doesn't block publishing the rest
    lines = gh_output.read_text(encoding="utf-8").splitlines()
    assert "new_pdf_ok=false" in lines
    assert any(l.startswith("parse_report=") for l in lines)


def test_check_pdf_reports_good_new_file(setup, monkeypatch, tmp_path):
    archive_dir, out, work = setup
    gh_output = tmp_path / "gh_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_output))
    build.main(["--archive-dir", str(archive_dir), "--out", str(out), "--work-dir", str(work),
                "--no-cache", "--check-pdf", "archive/2026-09-13_v2.pdf"])
    assert gh_output.read_text(encoding="utf-8").splitlines() == ["new_pdf_ok=true"]


def test_stale_check(tmp_path):
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    assert stale.check(archive_dir, 14, now)[0] is True  # nothing recorded yet
    archive.append_manifest(archive_dir, {"file": "a.pdf", "fetched_at": "2026-12-01T00:00:00+00:00"})
    assert stale.check(archive_dir, 14, now)[0] is False
    assert stale.check(archive_dir, 5, now)[0] is True
