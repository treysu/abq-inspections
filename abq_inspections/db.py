"""SQLite schema + upserts for the inspection data model (handoff section 3).

`report_versions` is written by fetch.py. Everything else is written by
export.py's ingest step: parse a PDF, geocode its establishments, then call
the upsert functions here before querying the DB back out to build the
map's GeoJSON.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS report_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    week_start TEXT NOT NULL,
    week_end TEXT NOT NULL,
    amended_on TEXT,
    sha256 TEXT NOT NULL UNIQUE,
    fetched_at TEXT NOT NULL,
    pdf_path TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS establishments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    address_raw TEXT NOT NULL,
    address_norm TEXT NOT NULL,
    lat REAL,
    lon REAL,
    geocode_source TEXT,
    geocode_confidence REAL,
    UNIQUE(name, address_norm)
);

CREATE TABLE IF NOT EXISTS permits (
    permit_number TEXT PRIMARY KEY,
    establishment_id INTEGER NOT NULL REFERENCES establishments(id),
    program_type TEXT NOT NULL,
    operational_status TEXT NOT NULL,
    last_seen_report_id INTEGER NOT NULL REFERENCES report_versions(id)
);

CREATE TABLE IF NOT EXISTS inspections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    permit_number TEXT NOT NULL REFERENCES permits(permit_number),
    inspection_id TEXT NOT NULL,
    date TEXT NOT NULL,
    inspection_type TEXT NOT NULL,
    result TEXT NOT NULL,
    class TEXT,
    venue_name TEXT,
    complaint_substantiated INTEGER,
    notes TEXT,
    pdf_page INTEGER,
    report_version_id INTEGER NOT NULL REFERENCES report_versions(id),
    UNIQUE(permit_number, date, inspection_id, inspection_type)
);

CREATE TABLE IF NOT EXISTS violations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inspection_row_id INTEGER NOT NULL REFERENCES inspections(id),
    category TEXT NOT NULL,
    item TEXT NOT NULL,
    observed TEXT,
    code_text TEXT,
    corrected_on_site INTEGER NOT NULL
);
"""


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def get_latest_report_version(conn: sqlite3.Connection) -> sqlite3.Row | None:
    conn.row_factory = sqlite3.Row
    # Newest report week first, then newest fetch within it. Ordering by
    # fetched_at alone breaks once backfilled past weeks (fetched after the
    # current week, but older) are in the table: fetch.py would compare the
    # live PDF against an old week and re-archive an unchanged report.
    cur = conn.execute("SELECT * FROM report_versions ORDER BY week_start DESC, fetched_at DESC LIMIT 1")
    return cur.fetchone()


def count_versions_for_week(conn: sqlite3.Connection, week_start: str) -> int:
    cur = conn.execute("SELECT COUNT(*) FROM report_versions WHERE week_start = ?", (week_start,))
    return cur.fetchone()[0]


def insert_report_version(
    conn: sqlite3.Connection,
    *,
    week_start: str,
    week_end: str,
    amended_on: str | None,
    sha256: str,
    fetched_at: str,
    pdf_path: str,
) -> int:
    cur = conn.execute(
        "INSERT INTO report_versions (week_start, week_end, amended_on, sha256, fetched_at, pdf_path) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (week_start, week_end, amended_on, sha256, fetched_at, pdf_path),
    )
    conn.commit()
    return cur.lastrowid


def upsert_establishment(
    conn: sqlite3.Connection,
    *,
    name: str,
    address_raw: str,
    address_norm: str,
    lat: float | None,
    lon: float | None,
    geocode_source: str | None,
    geocode_confidence: float | None,
) -> int:
    row = conn.execute(
        "SELECT id FROM establishments WHERE name = ? AND address_norm = ?", (name, address_norm)
    ).fetchone()
    if row is not None:
        conn.execute(
            "UPDATE establishments SET address_raw=?, lat=?, lon=?, geocode_source=?, geocode_confidence=? "
            "WHERE id=?",
            (address_raw, lat, lon, geocode_source, geocode_confidence, row[0]),
        )
        return row[0]
    cur = conn.execute(
        "INSERT INTO establishments (name, address_raw, address_norm, lat, lon, geocode_source, geocode_confidence) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (name, address_raw, address_norm, lat, lon, geocode_source, geocode_confidence),
    )
    return cur.lastrowid


def upsert_permit(
    conn: sqlite3.Connection,
    *,
    permit_number: str,
    establishment_id: int,
    program_type: str,
    operational_status: str,
    report_version_id: int,
) -> None:
    conn.execute(
        """
        INSERT INTO permits (permit_number, establishment_id, program_type, operational_status, last_seen_report_id)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(permit_number) DO UPDATE SET
            establishment_id=excluded.establishment_id,
            program_type=excluded.program_type,
            operational_status=excluded.operational_status,
            last_seen_report_id=excluded.last_seen_report_id
        """,
        (permit_number, establishment_id, program_type, operational_status, report_version_id),
    )


def replace_week_inspections(
    conn: sqlite3.Connection,
    *,
    week_start: str,
    report_version_id: int,
    rows: list[tuple[tuple, list[tuple]]],
) -> None:
    """Replace all inspections (and their violations) for `week_start` with
    `rows`, inside one transaction. `rows` is a list of
    (inspection_fields_tuple, [violation_fields_tuple, ...]).

    This deletes every inspection tied to *any* report_versions row for this
    week (including `report_version_id` itself, so re-running export.py for
    the same fetched PDF is idempotent) before inserting the new set — the
    "replace, don't duplicate" behavior an amended report needs.
    """
    with conn:
        version_ids = [
            r[0] for r in conn.execute(
                "SELECT id FROM report_versions WHERE week_start = ?", (week_start,)
            ).fetchall()
        ]
        if version_ids:
            ph = ",".join("?" * len(version_ids))
            insp_ids = [
                r[0] for r in conn.execute(
                    f"SELECT id FROM inspections WHERE report_version_id IN ({ph})", version_ids
                ).fetchall()
            ]
            if insp_ids:
                ph2 = ",".join("?" * len(insp_ids))
                conn.execute(f"DELETE FROM violations WHERE inspection_row_id IN ({ph2})", insp_ids)
                conn.execute(f"DELETE FROM inspections WHERE id IN ({ph2})", insp_ids)

        for insp_fields, violation_rows in rows:
            cur = conn.execute(
                """
                INSERT INTO inspections
                    (permit_number, inspection_id, date, inspection_type, result, class,
                     venue_name, complaint_substantiated, notes, pdf_page, report_version_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                insp_fields,
            )
            insp_row_id = cur.lastrowid
            for v_fields in violation_rows:
                conn.execute(
                    """
                    INSERT INTO violations (inspection_row_id, category, item, observed, code_text, corrected_on_site)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (insp_row_id, *v_fields),
                )
