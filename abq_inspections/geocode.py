"""Geocode establishment addresses with the US Census Geocoder.

Free, no API key. We use the single-address "onelineaddress" endpoint (not
the batch CSV-upload endpoint) since a week's report has on the order of
40-60 unique addresses — well within "just call it in a loop" territory,
and it avoids the batch endpoint's multipart-upload/response-CSV parsing
for no real benefit at this volume. Reconsider if Phase 7 backfill needs to
geocode hundreds of addresses at once.

Addresses Census can't place in the right quadrant fall back to
OpenStreetMap's Nominatim (exact house number only); see geocode_one.

Endpoint verified live 2026-09-23:
    GET https://geocoding.geo.census.gov/geocoder/locations/onelineaddress
        ?address=<text>&benchmark=Public_AR_Current&format=json
    -> {"result": {"addressMatches": [{"coordinates": {"x": lon, "y": lat}, ...}]}}
    (empty addressMatches list = no match, not an error)
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import requests

from .fetch import user_agent
from .parse import parse_pdf
from .textutils import normalize_address

CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
CENSUS_BENCHMARK = "Public_AR_Current"
USER_AGENT = "ABQInspectionMap/0.1 (personal, non-commercial data archiving project)"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_DELAY = 1.1  # seconds; the usage policy allows at most one request per second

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
    source: str  # 'census' | 'nominatim' | 'override' | 'no_match'
    confidence: float | None
    matched_address: str = ""

    @property
    def in_bbox(self) -> bool:
        if self.lat is None or self.lon is None:
            return False
        return BBOX_LAT[0] <= self.lat <= BBOX_LAT[1] and BBOX_LON[0] <= self.lon <= BBOX_LON[1]

    @property
    def publishable(self) -> bool:
        """Safe to draw on the map: inside Albuquerque, and not on the wrong
        side of town for its quadrant (unless it's a confirmed typo)."""
        if self.source == "override":
            return self.lat is not None
        return self.in_bbox and not needs_recheck(self)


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


# --- Albuquerque quadrants ---------------------------------------------
#
# Every ABQ street address ends in NE/NW/SE/SW. The dividing lines are
# Central Avenue (north/south) and the BNSF railroad (east/west). The
# Census geocoder often ignores the quadrant: "3015 CENTRAL AVE NE" comes
# back as two matches, one in Nob Hill and one west of downtown, and the
# first is the wrong one; "4100 CENTRAL AVE SW" comes back as a single
# match in the SE. So every candidate is checked against the quadrant the
# address names. The two lines are approximated by a few points each
# (good to a few hundred meters) and a candidate only counts as on the
# wrong side when it is past the line by more than QUADRANT_TOLERANCE.

# Railroad: (latitude, longitude) points, south to north.
_RAILROAD = [(34.90, -106.664), (35.00, -106.656), (35.05, -106.650), (35.084, -106.647),
             (35.12, -106.637), (35.16, -106.625), (35.20, -106.612), (35.30, -106.590)]
# Central Avenue: (longitude, latitude) points, west to east.
_CENTRAL = [(-106.90, 35.070), (-106.78, 35.072), (-106.724, 35.077), (-106.683, 35.088),
            (-106.673, 35.095), (-106.670, 35.094), (-106.659, 35.0865), (-106.653, 35.085),
            (-106.618, 35.081), (-106.600, 35.079), (-106.558, 35.075), (-106.497, 35.071),
            (-106.45, 35.070)]  # sampled from OpenStreetMap; bends north at Old Town
QUADRANT_TOLERANCE = 0.012  # degrees, about 1.1 km east-west / 1.3 km north-south
_QUADRANT_RE = re.compile(r"\b(NE|NW|SE|SW)\b")


def _interp(points: list[tuple[float, float]], x: float) -> float:
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


def quadrant_of(address_norm: str) -> str | None:
    """The quadrant an address names in its street part (before any unit)."""
    found = _QUADRANT_RE.findall(address_norm.split(",")[0])
    return found[-1] if found else None


def wrong_side(quadrant: str | None, lat: float, lon: float) -> bool:
    """True if (lat, lon) is clearly outside the named quadrant."""
    if not quadrant:
        return False
    rail_lon = _interp(_RAILROAD, lat)
    central_lat = _interp(_CENTRAL, lon)
    east_by = lon - rail_lon
    north_by = lat - central_lat
    ew_wrong = east_by < -QUADRANT_TOLERANCE if quadrant[1] == "E" else east_by > QUADRANT_TOLERANCE
    ns_wrong = north_by < -QUADRANT_TOLERANCE if quadrant[0] == "N" else north_by > QUADRANT_TOLERANCE
    return ew_wrong or ns_wrong


def _census_candidates(address_norm: str, session: requests.Session, timeout: int) -> list[GeocodeResult]:
    """Census matches, best attempt first. Two fallbacks for cases the
    primary lookup misses: a trailing unit/suite (e.g. ", E18") sometimes
    prevents a match even though the base street address alone resolves
    fine, and the Census2020 benchmark occasionally has a range the current
    one lacks. Each fallback drops the confidence a notch since it means the
    literal input didn't resolve as given. Stops at the first attempt that
    has a match on the right side of town."""
    base_query = address_norm.split(",")[0].strip()
    attempts = [(address_norm, CENSUS_BENCHMARK, 1.0)]
    if base_query != address_norm:
        attempts.append((base_query, CENSUS_BENCHMARK, 0.9))
    attempts.append((address_norm, "Public_AR_Census2020", 0.7))
    if base_query != address_norm:
        attempts.append((base_query, "Public_AR_Census2020", 0.6))

    quadrant = quadrant_of(address_norm)
    found: list[GeocodeResult] = []
    for query_text, benchmark, base_confidence in attempts:
        matches = _query_once(query_text, benchmark, session, timeout)
        for m in matches:
            found.append(GeocodeResult(
                address_norm=address_norm,
                lat=m["coordinates"]["y"],
                lon=m["coordinates"]["x"],
                source="census",
                confidence=base_confidence if len(matches) == 1 else base_confidence * 0.8,
                matched_address=m.get("matchedAddress", ""),
            ))
        if any(not wrong_side(quadrant, r.lat, r.lon) for r in found):
            break
    return found


def _nominatim_candidates(address_norm: str, session: requests.Session, timeout: int) -> list[GeocodeResult]:
    """OpenStreetMap matches for the exact house number. Street-level hits
    ("somewhere on Pan American Fwy") are rejected: a dot in the wrong block
    is worse than no dot. Usage policy: at most 1 request/second, an
    identifying User-Agent, results cached (geocode_cache.csv)."""
    street = address_norm.split(",")[0].strip()
    parts = street.split(" ")
    number = parts[0]
    if not number.isdigit() or len(parts) < 2:
        return []
    # OpenStreetMap matches street names loosely; insist the street's first
    # word appears in the road it returns ("JUAN BLVD" -> "Juan Tabo
    # Boulevard" is fine; "Odelia Road" for an unrelated query is not).
    street_word = parts[1].lower()
    time.sleep(NOMINATIM_DELAY)
    resp = session.get(
        NOMINATIM_URL,
        params={"q": f"{street}, Albuquerque, NM", "format": "jsonv2", "addressdetails": 1,
                "limit": 5, "countrycodes": "us"},
        headers={"User-Agent": user_agent()},
        timeout=timeout,
    )
    resp.raise_for_status()
    out = []
    for hit in resp.json():
        addr = hit.get("address", {})
        if addr.get("house_number", "").split(";")[0].strip() != number:
            continue
        if street_word not in addr.get("road", "").lower().split():
            continue
        out.append(GeocodeResult(
            address_norm=address_norm,
            lat=float(hit["lat"]),
            lon=float(hit["lon"]),
            source="nominatim",
            confidence=0.8,
            matched_address=f"{number} {addr.get('road', '')}".strip(),
        ))
    return out


def _distance_m(a: GeocodeResult, b: GeocodeResult) -> float:
    dlat = (a.lat - b.lat) * 111_000
    dlon = (a.lon - b.lon) * 91_000  # meters per degree of longitude at ABQ's latitude
    return (dlat * dlat + dlon * dlon) ** 0.5


def geocode_one(address_norm: str, session: requests.Session, timeout: int = 20) -> GeocodeResult:
    """Geocode one address: Census first, OpenStreetMap when Census has no
    match on the right side of town.

    1. A Census match in the named quadrant wins.
    2. Otherwise an OpenStreetMap match for the exact house number in the
       named quadrant.
    3. Otherwise, if Census and OpenStreetMap both put it at the same spot
       in a *different* quadrant, the report's quadrant is the typo
       ("4400 WYOMING BLVD NW": Wyoming only exists in the NE) and that spot
       is used, at low confidence.
    4. An address with no quadrant takes the first Census match, else the
       first OpenStreetMap match.
    Anything else is no_match.
    """
    if not has_street(address_norm):
        return GeocodeResult(address_norm, None, None, source="no_match", confidence=None)
    quadrant = quadrant_of(address_norm)
    census = _census_candidates(address_norm, session, timeout)
    right = [r for r in census if not wrong_side(quadrant, r.lat, r.lon)]
    if right:
        return right[0]

    osm = _nominatim_candidates(address_norm, session, timeout)
    right = [r for r in osm if not wrong_side(quadrant, r.lat, r.lon)]
    if right:
        return right[0]

    if quadrant:
        for c in census:
            for o in osm:
                if _distance_m(c, o) < 300:
                    c.confidence = 0.4
                    c.matched_address += " (quadrant differs from the report)"
                    return c
    elif census or osm:
        return (census or osm)[0]
    return GeocodeResult(address_norm, None, None, source="no_match", confidence=None)


def has_street(address_norm: str) -> bool:
    """A house number followed by a street name. A bare unit number ("12")
    left over from a bad name/address split is never geocodable."""
    return bool(re.match(r"^\d+[A-Z]?\s+[A-Z0-9]", address_norm.split(",")[0].strip()))


def needs_recheck(r: GeocodeResult) -> bool:
    """A cached result the current rules would not accept: no match, or a
    point on the wrong side of town that isn't a confirmed quadrant typo."""
    if r.source == "no_match":
        return True
    if not has_street(r.address_norm):
        return True
    if r.source == "override" or r.lat is None:
        return False
    return wrong_side(quadrant_of(r.address_norm), r.lat, r.lon) and "quadrant differs" not in r.matched_address


def geocode_addresses(
    addresses: list[str],
    cache_path: str | Path = DEFAULT_CACHE_PATH,
    overrides_path: str | Path = DEFAULT_OVERRIDES_PATH,
    delay: float = 0.2,
    recheck: bool = False,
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

        if addr not in cache or (recheck and needs_recheck(cache[addr])):
            cache[addr] = geocode_one(addr, session)
            cache_dirty = True
            time.sleep(delay)

        results[addr] = cache[addr]

    if cache_dirty:
        save_cache(cache_path, cache)

    for addr, r in results.items():
        if r.source == "no_match":
            problems.append(f"{addr!r}: no match (Census or OpenStreetMap)")
        elif not r.in_bbox:
            problems.append(f"{addr!r}: geocoded to ({r.lat}, {r.lon}), outside Albuquerque bounding box")
        elif not r.publishable:
            problems.append(f"{addr!r}: geocoded to ({r.lat}, {r.lon}), on the wrong side of town for its quadrant")

    return results, problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pdf_path", nargs="?", help="A parsed report PDF to pull establishment addresses from")
    ap.add_argument("--recheck", action="store_true",
                    help="Re-geocode every cached address the current rules reject (no match, wrong quadrant)")
    ap.add_argument("--cache-path", type=Path, default=DEFAULT_CACHE_PATH)
    ap.add_argument("--overrides-path", type=Path, default=DEFAULT_OVERRIDES_PATH)
    args = ap.parse_args(argv)

    if args.recheck:
        addresses = list(load_cache(args.cache_path))
    elif args.pdf_path:
        report = parse_pdf(args.pdf_path)
        addresses = [e.address_raw for e in report.establishments.values()]
    else:
        ap.error("give a PDF path or --recheck")

    results, problems = geocode_addresses(addresses, args.cache_path, args.overrides_path, recheck=args.recheck)

    ok = sum(1 for r in results.values() if r.publishable)
    total = len(results)
    pct = 100 * ok / total if total else 0.0
    print(f"Geocoded {ok}/{total} addresses on the map ({pct:.1f}%)")
    if problems:
        print(f"Problems ({len(problems)}):")
        for p in problems:
            print(f"  - {p}")

    return 0 if pct >= 95.0 else 1


if __name__ == "__main__":
    sys.exit(main())
