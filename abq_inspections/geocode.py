"""Geocode establishment addresses with the US Census Geocoder.

Free, no API key. We use the single-address "onelineaddress" endpoint (not
the batch CSV-upload endpoint) since a week's report has on the order of
40-60 unique addresses — well within "just call it in a loop" territory,
and it avoids the batch endpoint's multipart-upload/response-CSV parsing
for no real benefit at this volume. Reconsider if Phase 7 backfill needs to
geocode hundreds of addresses at once.

Endpoint verified live 2026-09-23:
    GET https://geocoding.geo.census.gov/geocoder/locations/onelineaddress
        ?address=<text>&benchmark=Public_AR_Current&format=json
    -> {"result": {"addressMatches": [{"coordinates": {"x": lon, "y": lat}, ...}]}}
    (empty addressMatches list = no match, not an error)
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import requests

from .parse import parse_pdf
from .textutils import normalize_address

CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
CENSUS_BENCHMARK = "Public_AR_Current"
USER_AGENT = "ABQInspectionMap/0.1 (personal, non-commercial data archiving project)"

# Rough Albuquerque bounding box (handoff section 3, Phase 3).
BBOX_LAT = (34.94, 35.22)
BBOX_LON = (-106.88, -106.47)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_PATH = REPO_ROOT / "data" / "geocode_cache.csv"
DEFAULT_OVERRIDES_PATH = REPO_ROOT / "data" / "geocode_overrides.csv"

CACHE_COLUMNS = ["address_norm", "lat", "lon", "source", "confidence", "matched_address"]


@dataclass
class GeocodeResult:
    address_norm: str
    lat: float | None
    lon: float | None
    source: str  # 'census' | 'override' | 'no_match'
    confidence: float | None
    matched_address: str = ""

    @property
    def in_bbox(self) -> bool:
        if self.lat is None or self.lon is None:
            return False
        return BBOX_LAT[0] <= self.lat <= BBOX_LAT[1] and BBOX_LON[0] <= self.lon <= BBOX_LON[1]


def load_cache(path: str | Path) -> dict[str, GeocodeResult]:
    path = Path(path)
    if not path.exists():
        return {}
    cache: dict[str, GeocodeResult] = {}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            cache[row["address_norm"]] = GeocodeResult(
                address_norm=row["address_norm"],
                lat=float(row["lat"]) if row["lat"] else None,
                lon=float(row["lon"]) if row["lon"] else None,
                source=row["source"],
                confidence=float(row["confidence"]) if row["confidence"] else None,
                matched_address=row.get("matched_address", ""),
            )
    return cache


def save_cache(path: str | Path, cache: dict[str, GeocodeResult]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CACHE_COLUMNS)
        writer.writeheader()
        for addr in sorted(cache):
            r = cache[addr]
            writer.writerow({
                "address_norm": r.address_norm,
                "lat": r.lat if r.lat is not None else "",
                "lon": r.lon if r.lon is not None else "",
                "source": r.source,
                "confidence": r.confidence if r.confidence is not None else "",
                "matched_address": r.matched_address,
            })


def load_overrides(path: str | Path) -> dict[str, tuple[float, float]]:
    path = Path(path)
    if not path.exists():
        return {}
    overrides: dict[str, tuple[float, float]] = {}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            overrides[row["address_norm"]] = (float(row["lat"]), float(row["lon"]))
    return overrides


def _query_once(query_text: str, benchmark: str, session: requests.Session, timeout: int) -> list[dict]:
    resp = session.get(
        CENSUS_URL,
        params={"address": f"{query_text}, Albuquerque, NM", "benchmark": benchmark, "format": "json"},
        headers={"User-Agent": USER_AGENT},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json().get("result", {}).get("addressMatches", [])


def query_census(address_norm: str, session: requests.Session, timeout: int = 20) -> GeocodeResult:
    """Geocode one address, with two fallbacks for cases the primary lookup
    misses: a trailing unit/suite (e.g. ", E18") sometimes prevents a match
    even though the base street address alone resolves fine, and the
    Census2020 benchmark occasionally has a range the current one lacks.
    Each fallback drops the confidence score a notch since it means the
    literal input didn't resolve as given.
    """
    base_query = address_norm.split(",")[0].strip()
    attempts = [(address_norm, CENSUS_BENCHMARK, 1.0)]
    if base_query != address_norm:
        attempts.append((base_query, CENSUS_BENCHMARK, 0.9))
    attempts.append((address_norm, "Public_AR_Census2020", 0.7))
    if base_query != address_norm:
        attempts.append((base_query, "Public_AR_Census2020", 0.6))

    for query_text, benchmark, base_confidence in attempts:
        matches = _query_once(query_text, benchmark, session, timeout)
        if matches:
            best = matches[0]
            coords = best["coordinates"]
            confidence = base_confidence if len(matches) == 1 else base_confidence * 0.5
            return GeocodeResult(
                address_norm=address_norm,
                lat=coords["y"],
                lon=coords["x"],
                source="census",
                confidence=confidence,
                matched_address=best.get("matchedAddress", ""),
            )
    return GeocodeResult(address_norm, None, None, source="no_match", confidence=None)


def geocode_addresses(
    addresses: list[str],
    cache_path: str | Path = DEFAULT_CACHE_PATH,
    overrides_path: str | Path = DEFAULT_OVERRIDES_PATH,
    delay: float = 0.2,
) -> tuple[dict[str, GeocodeResult], list[str]]:
    """Geocode every unique address_norm in `addresses`.

    Returns (results keyed by address_norm, problems list). A "problem" is
    an address that geocoded outside the Albuquerque bounding box or didn't
    match at all — the caller (export.py, Phase 4) should not publish a pin
    for those until data/geocode_overrides.csv is updated.
    """
    overrides = load_overrides(overrides_path)
    cache = load_cache(cache_path)
    problems: list[str] = []
    results: dict[str, GeocodeResult] = {}

    unique_norms = sorted({normalize_address(a) for a in addresses})
    session = requests.Session()
    cache_dirty = False

    for addr in unique_norms:
        if addr in overrides:
            lat, lon = overrides[addr]
            results[addr] = GeocodeResult(addr, lat, lon, source="override", confidence=1.0)
            continue

        if addr not in cache:
            cache[addr] = query_census(addr, session)
            cache_dirty = True
            time.sleep(delay)

        results[addr] = cache[addr]

    if cache_dirty:
        save_cache(cache_path, cache)

    for addr, r in results.items():
        if r.source == "no_match":
            problems.append(f"{addr!r}: Census geocoder found no match")
        elif not r.in_bbox:
            problems.append(f"{addr!r}: geocoded to ({r.lat}, {r.lon}), outside Albuquerque bounding box")

    return results, problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pdf_path", help="A parsed report PDF to pull establishment addresses from")
    ap.add_argument("--cache-path", type=Path, default=DEFAULT_CACHE_PATH)
    ap.add_argument("--overrides-path", type=Path, default=DEFAULT_OVERRIDES_PATH)
    args = ap.parse_args(argv)

    report = parse_pdf(args.pdf_path)
    addresses = [e.address_raw for e in report.establishments.values()]

    results, problems = geocode_addresses(addresses, args.cache_path, args.overrides_path)

    ok = sum(1 for r in results.values() if r.in_bbox)
    total = len(results)
    pct = 100 * ok / total if total else 0.0
    print(f"Geocoded {ok}/{total} addresses inside the Albuquerque bounding box ({pct:.1f}%)")
    if problems:
        print(f"Problems ({len(problems)}):")
        for p in problems:
            print(f"  - {p}")

    return 0 if pct >= 95.0 else 1


if __name__ == "__main__":
    sys.exit(main())
