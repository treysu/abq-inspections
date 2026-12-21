"""DB ingestion of one parsed report, and the site's data files built from
the DB.

build.py drives this: it rebuilds the DB from the archive by calling
`ingest` once per archived PDF (oldest first), then `write_site_data`.

Site data layout (under <out>/data/):
  index.json           every establishment with just what the map, list and
                       filters need (one small file the page loads up front)
  places/<id>.json     one establishment's full inspection history, loaded
                       when someone opens it
  latest.json          report metadata: newest week, report list, counts
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import db
from .geocode import DEFAULT_CACHE_PATH, DEFAULT_OVERRIDES_PATH, geocode_addresses
from .parse import ParsedReport
from .textutils import normalize_address

RESULT_ORDER = ["approved", "conditional", "unsatisfactory", "closure"]
RESULT_LABELS = {
    "approved": "Approved",
    "conditional": "Conditional Approved",
    "unsatisfactory": "Unsatisfactory",
    "closure": "Closed",
}


def ingest(report: ParsedReport, report_version_id: int, conn) -> list[str]:
    """Upsert establishments/permits/inspections/violations for one parsed
    report. Returns geocode problems (addresses not published as pins)."""
    geo_results, geo_problems = geocode_addresses(
        [e.address_raw for e in report.establishments.values()],
        DEFAULT_CACHE_PATH,
        DEFAULT_OVERRIDES_PATH,
    )

    est_id_by_key: dict[tuple[str, str], int] = {}
    for est in report.establishments.values():
        addr_norm = normalize_address(est.address_raw)
        geo = geo_results.get(addr_norm)
        publishable = geo is not None and geo.publishable
        est_id_by_key[(est.name, addr_norm)] = db.upsert_establishment(
            conn,
            name=est.name,
            address_raw=est.address_raw,
            address_norm=addr_norm,
            lat=geo.lat if publishable else None,
            lon=geo.lon if publishable else None,
            geocode_source=geo.source if geo else None,
            geocode_confidence=geo.confidence if geo else None,
        )

    for permit in report.permits.values():
        db.upsert_permit(
            conn,
            permit_number=permit.permit_number,
            establishment_id=est_id_by_key[(permit.establishment_name, normalize_address(permit.address_raw))],
            program_type=permit.program_type,
            operational_status=permit.operational_status,
            report_version_id=report_version_id,
        )

    rows = []
    for insp in report.inspections:
        if insp.permit_number is None:
            continue  # unresolved summary-only row; report.problems is non-empty in this case anyway
        insp_fields = (
            insp.permit_number,
            insp.inspection_id,
            insp.date.isoformat(),
            insp.inspection_type,
            insp.result,
            insp.class_,
            insp.venue_name,
            None if insp.complaint_substantiated is None else int(insp.complaint_substantiated),
            insp.notes,
            insp.pdf_page,
            report_version_id,
        )
        violation_rows = [
            (v.category, v.item, v.observed, v.code_text, int(v.corrected_on_site))
            for v in insp.violations
        ]
        rows.append((insp_fields, violation_rows))

    db.replace_week_inspections(
        conn, week_start=report.header.week_start.isoformat(), report_version_id=report_version_id, rows=rows
    )
    return geo_problems


# --------------------------------------------------------------------------
# Reading the DB back out
# --------------------------------------------------------------------------

def inspection_type_bucket(inspection_type: str) -> str:
    low = inspection_type.lower()
    if "complaint" in low:
        return "complaint"
    if "routine" in low:
        return "routine"
    return "other"


def place_id(name: str, address_norm: str) -> str:
    """Stable, URL-safe id for an establishment: readable slug + short hash
    of (name, normalized address). Unlike DB row ids it survives rebuilds,
    so links to /#place=<id> keep working week to week."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "place"
    digest = hashlib.sha1(f"{name}|{address_norm}".encode("utf-8")).hexdigest()[:6]
    return f"{slug}-{digest}"


def build_places(conn) -> list[dict]:
    """Every establishment that has at least one inspection, with its full
    history (newest first). Establishments without coordinates are included
    with lat/lon None: the list can show them even though the map can't."""
    conn.row_factory = sqlite3.Row
    places = []
    for est in conn.execute("SELECT * FROM establishments ORDER BY name, address_norm").fetchall():
        inspections = conn.execute(
            "SELECT i.*, r.pdf_path, r.week_start AS report_week_start FROM inspections i "
            "JOIN permits p ON p.permit_number = i.permit_number "
            "JOIN report_versions r ON r.id = i.report_version_id "
            "WHERE p.establishment_id = ? ORDER BY i.date DESC, i.id DESC",
            (est["id"],),
        ).fetchall()
        if not inspections:
            continue

        history = []
        for insp in inspections:
            violations = conn.execute(
                "SELECT * FROM violations WHERE inspection_row_id = ? ORDER BY id", (insp["id"],)
            ).fetchall()
            history.append({
                "date": insp["date"],
                "inspection_id": insp["inspection_id"],
                # A place can hold several permits (kitchen and bar, a
                # supermarket's deli and bakery); each is inspected
                # separately, so the same date can appear once per permit.
                "permit_number": insp["permit_number"],
                "inspection_type": insp["inspection_type"],
                "inspection_type_bucket": inspection_type_bucket(insp["inspection_type"]),
                "result": insp["result"],
                "result_label": RESULT_LABELS.get(insp["result"], insp["result"]),
                "class": insp["class"],
                "venue_name": insp["venue_name"],
                "complaint_substantiated": (
                    None if insp["complaint_substantiated"] is None else bool(insp["complaint_substantiated"])
                ),
                "notes": insp["notes"],
                "pdf_page": insp["pdf_page"],
                "report_week_start": insp["report_week_start"],
                # Relative to the site root, where build.py copies archive/.
                "pdf_url": f"{insp['pdf_path']}#page={insp['pdf_page']}" if insp["pdf_page"] else insp["pdf_path"],
                "violations": [
                    {
                        "category": v["category"],
                        "item": v["item"],
                        "observed": v["observed"],
                        "code_text": v["code_text"],
                        "corrected_on_site": bool(v["corrected_on_site"]),
                    }
                    for v in violations
                ],
            })

        latest = history[0]
        places.append({
            "id": place_id(est["name"], est["address_norm"]),
            "name": est["name"],
            "address": est["address_raw"],
            "lat": est["lat"],
            "lon": est["lon"],
            "latest_result": latest["result"],
            "latest_result_label": latest["result_label"],
            "latest_date": latest["date"],
            "history": history,
        })
    return places


def list_reports(conn) -> list[dict]:
    """Report versions that currently own at least one inspection, newest
    first: the map's report filter options. Superseded versions of an
    amended week own nothing after replace_week_inspections, so each week
    appears once."""
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT r.week_start, r.week_end, r.amended_on, r.pdf_path, COUNT(i.id) AS num_inspections "
        "FROM report_versions r JOIN inspections i ON i.report_version_id = r.id "
        "GROUP BY r.id ORDER BY r.week_start DESC"
    ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# Writers
# --------------------------------------------------------------------------

def index_entry(place: dict) -> dict:
    """The slim per-place record in index.json: enough for markers, the
    list, and every filter, without violation text."""
    return {
        "id": place["id"],
        "name": place["name"],
        "address": place["address"],
        "lat": place["lat"],
        "lon": place["lon"],
        "latest_result": place["latest_result"],
        "latest_date": place["latest_date"],
        "num_permits": len({h["permit_number"] for h in place["history"]}),
        "history": [
            {
                "date": h["date"],
                "result": h["result"],
                "type": h["inspection_type_bucket"],
                "week": h["report_week_start"],
                "categories": sorted({v["category"] for v in h["violations"] if v["category"].strip()}),
                "num_violations": len(h["violations"]),
            }
            for h in place["history"]
        ],
    }


def week_stats(places: list[dict], week_start: str) -> dict:
    counts = {r: 0 for r in RESULT_ORDER}
    for p in places:
        for h in p["history"]:
            if h["report_week_start"] == week_start:
                counts[h["result"]] = counts.get(h["result"], 0) + 1
    return {"week_start": week_start, "inspections": sum(counts.values()), "by_result": counts}


def write_json(path: Path, obj, *, pretty: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        if pretty:
            json.dump(obj, f, indent=2, ensure_ascii=False)
        else:
            json.dump(obj, f, separators=(",", ":"), ensure_ascii=False)


def write_site_data(
    conn,
    out_dir: Path,
    *,
    unpublished: list[str],
    skipped_reports: list[dict],
    base_url: str = "",
) -> dict:
    """Write data/, downloads/ and feed.xml under `out_dir` (the site root).
    Returns latest.json's contents."""
    from .feed import build_atom_feed  # local import: feed imports from this module

    places = build_places(conn)
    reports = list_reports(conn)
    if not reports:
        raise ValueError("No reports in the DB; nothing to publish.")
    newest = reports[0]

    data_dir = out_dir / "data"
    write_json(data_dir / "index.json", {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "places": [index_entry(p) for p in places],
    })
    for p in places:
        write_json(data_dir / "places" / f"{p['id']}.json", p)

    categories = sorted({v["category"] for p in places for h in p["history"] for v in h["violations"] if v["category"].strip()})
    latest = {
        "week_start": newest["week_start"],
        "week_end": newest["week_end"],
        "amended_on": newest["amended_on"],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "num_establishments_published": sum(1 for p in places if p["lat"] is not None),
        "num_establishments_total": len(places),
        "num_inspections": sum(len(p["history"]) for p in places),
        "unpublished": unpublished,
        "skipped_reports": skipped_reports,
        "categories": categories,
        "latest_week": week_stats(places, newest["week_start"]),
        "reports": [{k: r[k] for k in ("week_start", "week_end", "amended_on", "num_inspections", "pdf_path")}
                    for r in reports],
    }
    write_json(data_dir / "latest.json", latest, pretty=True)

    write_downloads(places, out_dir / "downloads")
    (out_dir / "feed.xml").write_text(build_atom_feed(places, base_url=base_url), encoding="utf-8")
    return latest


INSPECTION_CSV_FIELDS = [
    "place_id", "name", "address", "lat", "lon", "date", "inspection_id", "inspection_type",
    "result", "class", "venue_name", "complaint_substantiated", "num_violations",
    "report_week_start", "pdf_url",
]
VIOLATION_CSV_FIELDS = [
    "place_id", "name", "date", "inspection_id", "category", "item", "observed",
    "corrected_on_site", "code_text",
]


def write_downloads(places: list[dict], downloads_dir: Path) -> None:
    downloads_dir.mkdir(parents=True, exist_ok=True)
    with open(downloads_dir / "inspections.csv", "w", newline="", encoding="utf-8") as fi, \
         open(downloads_dir / "violations.csv", "w", newline="", encoding="utf-8") as fv:
        wi = csv.DictWriter(fi, fieldnames=INSPECTION_CSV_FIELDS)
        wv = csv.DictWriter(fv, fieldnames=VIOLATION_CSV_FIELDS)
        wi.writeheader()
        wv.writeheader()
        for p in places:
            for h in p["history"]:
                wi.writerow({
                    "place_id": p["id"], "name": p["name"], "address": p["address"],
                    "lat": p["lat"], "lon": p["lon"], "date": h["date"],
                    "inspection_id": h["inspection_id"], "inspection_type": h["inspection_type"],
                    "result": h["result"], "class": h["class"], "venue_name": h["venue_name"],
                    "complaint_substantiated": h["complaint_substantiated"],
                    "num_violations": len(h["violations"]),
                    "report_week_start": h["report_week_start"], "pdf_url": h["pdf_url"],
                })
                for v in h["violations"]:
                    wv.writerow({
                        "place_id": p["id"], "name": p["name"], "date": h["date"],
                        "inspection_id": h["inspection_id"], "category": v["category"],
                        "item": v["item"], "observed": v["observed"],
                        "corrected_on_site": v["corrected_on_site"], "code_text": v["code_text"],
                    })
