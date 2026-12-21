"""Tests for export.py: DB ingestion + site data generation.
Geocoding is mocked (no network) — geocode.py has its own test coverage."""
import csv
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from abq_inspections import db, export
from abq_inspections import geocode as geocode_mod
from abq_inspections.parse import parse_pdf

FIXTURE = Path(__file__).parent / "fixtures" / "2026-09-13.pdf"


def _fake_geocode_addresses(addresses, cache_path, overrides_path):
    """Every address geocodes successfully inside the bounding box, except
    the one known-unresolvable fixture address, so tests exercise both the
    "published" and "excluded" paths without hitting the network."""
    results = {}
    problems = []
    for a in addresses:
        norm = a.strip().upper()
        if "5368 PAN AMERICAN" in norm:
            results[norm] = geocode_mod.GeocodeResult(norm, None, None, source="no_match", confidence=None)
            problems.append(f"{norm!r}: Census geocoder found no match")
        else:
            # A point inside the address's own quadrant, so the quadrant
            # check (GeocodeResult.publishable) accepts it.
            lat, lon = {
                "NE": (35.11, -106.58), "NW": (35.11, -106.69),
                "SE": (35.06, -106.58), "SW": (35.06, -106.69),
            }.get(geocode_mod.quadrant_of(norm), (35.08, -106.6))
            results[norm] = geocode_mod.GeocodeResult(norm, lat, lon, source="census", confidence=1.0)
    return results, problems


@pytest.fixture(scope="module")
def parsed_report():
    report = parse_pdf(FIXTURE)
    assert report.problems == []
    return report


@pytest.fixture
def conn_and_report(parsed_report, tmp_path, monkeypatch):
    monkeypatch.setattr(export, "geocode_addresses", _fake_geocode_addresses)
    db_path = tmp_path / "inspections.sqlite"
    conn = db.get_connection(db_path)
    db.init_schema(conn)
    report_version_id = db.insert_report_version(
        conn, week_start="2026-09-13", week_end="2026-09-19", amended_on="2026-09-21",
        sha256="deadbeef", fetched_at="2026-09-23T00:00:00Z", pdf_path="archive/2026-09-13_v1.pdf",
    )
    return conn, parsed_report, report_version_id


def _ingest(conn_and_report):
    conn, report, report_version_id = conn_and_report
    geo_problems = export.ingest(report, report_version_id, conn)
    conn.commit()
    return conn, report, geo_problems


def _by_name(places, name):
    return [p for p in places if p["name"] == name]


def test_ingest_and_build_places(conn_and_report):
    conn, report, geo_problems = _ingest(conn_and_report)
    assert any("PAN AMERICAN" in p for p in geo_problems)

    places = export.build_places(conn)
    assert len(places) == len(report.establishments)
    mapped = [p for p in places if p["lat"] is not None]
    assert len(mapped) == len(places) - 1  # the one unresolved address has no pin...
    assert _by_name(places, "SONIC DRIVE IN 8")[0]["lat"] is not None
    no_bull = _by_name(places, "NO BULL PRIME MEATS LLC")[0]
    assert no_bull["lat"] is None and no_bull["history"]  # ...but is still listed


def test_place_ids_are_stable_and_unique(conn_and_report):
    conn, _, _ = _ingest(conn_and_report)
    places = export.build_places(conn)
    ids = [p["id"] for p in places]
    assert len(ids) == len(set(ids))
    assert all(re.fullmatch(r"[a-z0-9-]+-[0-9a-f]{6}", i) for i in ids)
    assert export.place_id("BOBS BURGERS ONE INC", "1 MAIN ST") == export.place_id("BOBS BURGERS ONE INC", "1 MAIN ST")
    assert export.place_id("BOBS BURGERS ONE INC", "1 MAIN ST") != export.place_id("BOBS BURGERS ONE INC", "2 MAIN ST")


def test_history_sorted_most_recent_first(conn_and_report):
    conn, _, _ = _ingest(conn_and_report)
    cpk = _by_name(export.build_places(conn), "CHICAGO PIZZA KITCHEN")[0]
    dates = [h["date"] for h in cpk["history"]]
    assert dates == sorted(dates, reverse=True)
    assert cpk["latest_date"] == dates[0]


def test_isotopes_park_aggregates_all_subvenues(conn_and_report):
    conn, _, _ = _ingest(conn_and_report)
    isotopes = _by_name(export.build_places(conn), "ISOTOPES PARK - OVATIONS")
    assert len(isotopes) == 1  # one place, not one per permit/venue
    venue_names = {h["venue_name"] for h in isotopes[0]["history"] if h["venue_name"]}
    assert "Sugar Shack" in venue_names
    assert "Batters Up" in venue_names


def test_pdf_link_is_relative_to_site_root_with_page_anchor(conn_and_report):
    conn, _, _ = _ingest(conn_and_report)
    bobs = _by_name(export.build_places(conn), "BOBS BURGERS ONE INC")[0]
    h = bobs["history"][0]
    assert h["pdf_url"] == "archive/2026-09-13_v1.pdf#page=5"
    assert h["report_week_start"] == "2026-09-13"


def test_reingesting_same_report_is_idempotent(conn_and_report):
    conn, report, report_version_id = conn_and_report
    export.ingest(report, report_version_id, conn)
    conn.commit()
    export.ingest(report, report_version_id, conn)
    conn.commit()

    total_inspections = conn.execute("SELECT COUNT(*) FROM inspections").fetchone()[0]
    assert total_inspections == len(report.inspections)


def test_amended_report_replaces_not_duplicates(conn_and_report):
    conn, report, report_version_id = conn_and_report
    export.ingest(report, report_version_id, conn)
    conn.commit()

    amended_version_id = db.insert_report_version(
        conn, week_start="2026-09-13", week_end="2026-09-19", amended_on="2026-09-21",
        sha256="feedface", fetched_at="2026-09-24T00:00:00Z", pdf_path="archive/2026-09-13_v2.pdf",
    )
    export.ingest(report, amended_version_id, conn)
    conn.commit()

    total_inspections = conn.execute("SELECT COUNT(*) FROM inspections").fetchone()[0]
    assert total_inspections == len(report.inspections)
    remaining_version_ids = {
        r[0] for r in conn.execute("SELECT DISTINCT report_version_id FROM inspections").fetchall()
    }
    assert remaining_version_ids == {amended_version_id}


def test_write_site_data_outputs(conn_and_report, tmp_path):
    conn, report, _ = _ingest(conn_and_report)
    out = tmp_path / "dist"
    latest = export.write_site_data(
        conn, out, unpublished=["NO BULL PRIME MEATS LLC (5368 PAN AMERICAN FWY NE)"], skipped_reports=[],
        base_url="https://example.org/abq",
    )

    index = json.loads((out / "data" / "index.json").read_text(encoding="utf-8"))
    on_disk = json.loads((out / "data" / "latest.json").read_text(encoding="utf-8"))
    assert on_disk == latest
    assert latest["week_start"] == "2026-09-13"
    assert latest["amended_on"] == "2026-09-21"
    assert latest["num_establishments_total"] == len(index["places"])
    assert latest["num_establishments_published"] == len(index["places"]) - 1
    assert latest["num_inspections"] == len(report.inspections)
    assert latest["latest_week"]["inspections"] == len(report.inspections)
    assert latest["reports"] == [{
        "week_start": "2026-09-13", "week_end": "2026-09-19", "amended_on": "2026-09-21",
        "num_inspections": len(report.inspections), "pdf_path": "archive/2026-09-13_v1.pdf",
    }]
    assert latest["categories"] == sorted(latest["categories"]) and latest["categories"]

    # Index is slim: no violation text; detail files carry the full history.
    entry = index["places"][0]
    assert set(entry["history"][0]) == {"date", "result", "type", "week", "categories", "num_violations"}
    detail = json.loads((out / "data" / "places" / f"{entry['id']}.json").read_text(encoding="utf-8"))
    assert detail["name"] == entry["name"]
    assert len(detail["history"]) == len(entry["history"])
    assert len(list((out / "data" / "places").glob("*.json"))) == len(index["places"])

    # Downloads: one CSV row per inspection / per violation.
    with open(out / "downloads" / "inspections.csv", encoding="utf-8") as f:
        assert len(list(csv.DictReader(f))) == len(report.inspections)
    with open(out / "downloads" / "violations.csv", encoding="utf-8") as f:
        assert len(list(csv.DictReader(f))) == sum(len(i.violations) for i in report.inspections)

    # Feed: valid Atom, absolute links when a base URL is given.
    feed = ET.parse(out / "feed.xml").getroot()
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entries = feed.findall("a:entry", ns)
    bad = [i for i in report.inspections if i.result in ("closure", "unsatisfactory")]
    assert len(entries) == min(len(bad), 60)
    for e in entries:
        assert e.find("a:link", ns).get("href").startswith("https://example.org/abq/#place=")
