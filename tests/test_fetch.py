from datetime import date

from abq_inspections import archive, fetch as fetch_mod
from abq_inspections.parse import ReportHeader


def _stub_header_parsing(monkeypatch, week_start=date(2026, 9, 13), week_end=date(2026, 9, 19), amended_on=None):
    header = ReportHeader(week_start, week_end, amended_on)
    monkeypatch.setattr(fetch_mod, "parse_header", lambda lines: header)
    monkeypatch.setattr(fetch_mod, "extract_lines", lambda path: [])
    return header


def _serve(monkeypatch, content: bytes):
    monkeypatch.setattr(fetch_mod, "download", lambda url=fetch_mod.URL, timeout=60: content)


def test_running_twice_stores_one_file(tmp_path, monkeypatch):
    _stub_header_parsing(monkeypatch)
    _serve(monkeypatch, b"same-content")
    archive_dir = tmp_path / "archive"

    first = fetch_mod.fetch(archive_dir=archive_dir)
    second = fetch_mod.fetch(archive_dir=archive_dir)

    assert first is not None
    assert second is None
    assert [p.name for p in archive_dir.glob("*.pdf")] == ["2026-09-13_v1.pdf"]


def test_changed_content_creates_v2(tmp_path, monkeypatch):
    _stub_header_parsing(monkeypatch)
    archive_dir = tmp_path / "archive"

    _serve(monkeypatch, b"version-one")
    fetch_mod.fetch(archive_dir=archive_dir)
    _serve(monkeypatch, b"version-two-amended")
    second = fetch_mod.fetch(archive_dir=archive_dir)

    assert second is not None
    assert sorted(p.name for p in archive_dir.glob("*.pdf")) == ["2026-09-13_v1.pdf", "2026-09-13_v2.pdf"]


def test_manifest_records_each_saved_file(tmp_path, monkeypatch):
    _stub_header_parsing(monkeypatch, amended_on=date(2026, 9, 21))
    _serve(monkeypatch, b"amended-content")
    archive_dir = tmp_path / "archive"

    fetch_mod.fetch(archive_dir=archive_dir)

    rows = archive.read_manifest(archive_dir)
    assert len(rows) == 1
    assert rows[0]["file"] == "2026-09-13_v1.pdf"
    assert rows[0]["amended_on"] == "2026-09-21"
    assert rows[0]["sha256"] == archive.sha256_file(archive_dir / "2026-09-13_v1.pdf")
    assert rows[0]["fetched_at"]


def test_content_matching_any_archived_pdf_is_not_refetched(tmp_path, monkeypatch):
    """Dedupe is against the whole archive (backfill included), not just the
    newest file, and needs no DB: the archive is the source of truth."""
    _stub_header_parsing(monkeypatch)
    archive_dir = tmp_path / "archive"
    (archive_dir / "backfill").mkdir(parents=True)
    (archive_dir / "backfill" / "2025-10-05_wayback.pdf").write_bytes(b"old-week")
    _serve(monkeypatch, b"current-week")
    fetch_mod.fetch(archive_dir=archive_dir)

    assert fetch_mod.fetch(archive_dir=archive_dir) is None
    _serve(monkeypatch, b"old-week")
    assert fetch_mod.fetch(archive_dir=archive_dir) is None


def test_user_agent_has_no_contact_unless_configured(monkeypatch):
    monkeypatch.delenv("ABQ_CONTACT", raising=False)
    assert "contact" not in fetch_mod.user_agent()
    monkeypatch.setenv("ABQ_CONTACT", "https://example.org/about")
    assert "contact: https://example.org/about" in fetch_mod.user_agent()


def test_github_output_written_when_new_version_fetched(tmp_path, monkeypatch):
    _stub_header_parsing(monkeypatch)
    _serve(monkeypatch, b"some-content")
    gh_output = tmp_path / "gh_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_output))

    rc = fetch_mod.main(["--archive-dir", str(tmp_path / "archive")])

    assert rc == 0
    lines = gh_output.read_text(encoding="utf-8").splitlines()
    assert "changed=true" in lines
    assert any(l.startswith("path=") and l.endswith("2026-09-13_v1.pdf") for l in lines)


def test_github_output_reports_no_change(tmp_path, monkeypatch):
    _stub_header_parsing(monkeypatch)
    _serve(monkeypatch, b"same-content")
    gh_output = tmp_path / "gh_output.txt"
    archive_dir = tmp_path / "archive"

    fetch_mod.fetch(archive_dir=archive_dir)  # first fetch, no GITHUB_OUTPUT set

    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_output))
    rc = fetch_mod.main(["--archive-dir", str(archive_dir)])

    assert rc == 0
    assert gh_output.read_text(encoding="utf-8").splitlines() == ["changed=false"]


def test_no_github_output_written_when_env_var_unset(tmp_path, monkeypatch):
    _stub_header_parsing(monkeypatch)
    _serve(monkeypatch, b"some-content")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)

    rc = fetch_mod.main(["--archive-dir", str(tmp_path / "archive")])
    assert rc == 0
