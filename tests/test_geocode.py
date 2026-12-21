"""Tests for geocode.py. All Census API calls are mocked — no network
access here, since we already have a live smoke test (run manually via
`python -m abq_inspections.geocode`) that exercises the real endpoint."""
from abq_inspections import geocode as geocode_mod


def _stub_query(monkeypatch, responses: dict[str, dict]):
    """responses maps address_norm -> a canned GeocodeResult, and tracks
    how many times each address was actually queried."""
    calls: list[str] = []

    def fake_geocode_one(address_norm, session, timeout=20):
        calls.append(address_norm)
        return responses[address_norm]

    monkeypatch.setattr(geocode_mod, "geocode_one", fake_geocode_one)
    return calls


def test_never_geocodes_the_same_address_twice(tmp_path, monkeypatch):
    downtown = geocode_mod.GeocodeResult("100 MAIN ST", 35.08, -106.65, source="census", confidence=1.0)
    calls = _stub_query(monkeypatch, {"100 MAIN ST": downtown})

    cache_path = tmp_path / "geocode_cache.csv"
    overrides_path = tmp_path / "geocode_overrides.csv"

    results1, _ = geocode_mod.geocode_addresses(["100 Main St"], cache_path, overrides_path, delay=0)
    results2, _ = geocode_mod.geocode_addresses(["100 Main St"], cache_path, overrides_path, delay=0)

    assert calls == ["100 MAIN ST"]  # only queried once across both calls
    assert results1["100 MAIN ST"].lat == 35.08
    assert results2["100 MAIN ST"].lat == 35.08


def test_cache_persists_to_disk_across_process_runs(tmp_path, monkeypatch):
    result = geocode_mod.GeocodeResult("200 OAK AVE", 35.1, -106.6, source="census", confidence=1.0)
    _stub_query(monkeypatch, {"200 OAK AVE": result})
    cache_path = tmp_path / "geocode_cache.csv"
    overrides_path = tmp_path / "geocode_overrides.csv"

    geocode_mod.geocode_addresses(["200 Oak Ave"], cache_path, overrides_path, delay=0)
    assert cache_path.exists()

    cache = geocode_mod.load_cache(cache_path)
    assert cache["200 OAK AVE"].lat == 35.1


def test_override_wins_over_census_result(tmp_path, monkeypatch):
    census_result = geocode_mod.GeocodeResult("300 ELM ST", 40.0, -70.0, source="census", confidence=1.0)  # wrong, e.g. outside NM
    calls = _stub_query(monkeypatch, {"300 ELM ST": census_result})

    cache_path = tmp_path / "geocode_cache.csv"
    overrides_path = tmp_path / "geocode_overrides.csv"
    overrides_path.write_text("address_norm,lat,lon\n300 ELM ST,35.1,-106.6\n", encoding="utf-8")

    results, problems = geocode_mod.geocode_addresses(["300 Elm St"], cache_path, overrides_path, delay=0)

    assert results["300 ELM ST"].lat == 35.1
    assert results["300 ELM ST"].source == "override"
    assert calls == []  # never even queried; override short-circuits
    assert problems == []


def test_no_match_is_reported_as_a_problem(tmp_path, monkeypatch):
    no_match = geocode_mod.GeocodeResult("999 NOWHERE RD", None, None, source="no_match", confidence=None)
    _stub_query(monkeypatch, {"999 NOWHERE RD": no_match})
    cache_path = tmp_path / "geocode_cache.csv"
    overrides_path = tmp_path / "geocode_overrides.csv"

    results, problems = geocode_mod.geocode_addresses(["999 Nowhere Rd"], cache_path, overrides_path, delay=0)

    assert results["999 NOWHERE RD"].in_bbox is False
    assert len(problems) == 1
    assert "no match" in problems[0]


def test_out_of_bbox_result_is_flagged_and_not_published(tmp_path, monkeypatch):
    far_away = geocode_mod.GeocodeResult("1 FAR ST", 40.0, -74.0, source="census", confidence=1.0)  # New York, not ABQ
    _stub_query(monkeypatch, {"1 FAR ST": far_away})
    cache_path = tmp_path / "geocode_cache.csv"
    overrides_path = tmp_path / "geocode_overrides.csv"

    results, problems = geocode_mod.geocode_addresses(["1 Far St"], cache_path, overrides_path, delay=0)

    assert results["1 FAR ST"].in_bbox is False
    assert len(problems) == 1
    assert "outside Albuquerque bounding box" in problems[0]


def test_in_bbox_result_not_flagged(tmp_path, monkeypatch):
    downtown_abq = geocode_mod.GeocodeResult("2 CENTRAL AVE", 35.08, -106.65, source="census", confidence=1.0)
    _stub_query(monkeypatch, {"2 CENTRAL AVE": downtown_abq})
    cache_path = tmp_path / "geocode_cache.csv"
    overrides_path = tmp_path / "geocode_overrides.csv"

    results, problems = geocode_mod.geocode_addresses(["2 Central Ave"], cache_path, overrides_path, delay=0)

    assert results["2 CENTRAL AVE"].in_bbox is True
    assert problems == []


# --- Quadrant-aware selection (geocode_one) --------------------------------

def _census_match(lat, lon, matched):
    return {"coordinates": {"x": lon, "y": lat}, "matchedAddress": matched}


def _stub_sources(monkeypatch, census: dict, osm: dict):
    """census maps query text -> list of raw Census matches; osm maps the
    street part -> list of raw Nominatim hits."""
    monkeypatch.setattr(geocode_mod, "_query_once",
                        lambda q, benchmark, session, timeout: census.get(q, []))

    class Resp:
        def __init__(self, data): self.data = data
        def raise_for_status(self): pass
        def json(self): return self.data

    class Session:
        def get(self, url, params, headers, timeout):
            return Resp(osm.get(params["q"].split(",")[0], []))

    monkeypatch.setattr(geocode_mod, "NOMINATIM_DELAY", 0)
    return Session()


def _osm_hit(lat, lon, number, road):
    return {"lat": str(lat), "lon": str(lon), "address": {"house_number": number, "road": road}}


def test_picks_the_census_match_in_the_named_quadrant(monkeypatch):
    # Census returns the west-side 3015 Central first; Nob Hill is right.
    s = _stub_sources(monkeypatch, {"3015 CENTRAL AVE NE": [
        _census_match(35.0905, -106.6800, "3015 CENTRAL AVE, ALBUQUERQUE, NM, 87104"),
        _census_match(35.0809, -106.6118, "3015 CENTRAL AVE, ALBUQUERQUE, NM, 87106"),
    ]}, {})
    r = geocode_mod.geocode_one("3015 CENTRAL AVE NE", s)
    assert (r.lat, r.lon, r.source) == (35.0809, -106.6118, "census")


def test_wrong_quadrant_census_match_falls_back_to_openstreetmap(monkeypatch):
    s = _stub_sources(
        monkeypatch,
        {"4100 CENTRAL AVE SW": [_census_match(35.079, -106.597, "4100 CENTRAL AVE, ALBUQUERQUE, NM, 87108")]},
        {"4100 CENTRAL AVE SW": [_osm_hit(35.0854, -106.6848, "4100", "Central Avenue Southwest")]},
    )
    r = geocode_mod.geocode_one("4100 CENTRAL AVE SW", s)
    assert (r.lat, r.lon, r.source) == (35.0854, -106.6848, "nominatim")
    assert r.publishable


def test_openstreetmap_street_level_hit_is_rejected(monkeypatch):
    # No house number in the hit: "somewhere on Pan American Fwy" is no match.
    s = _stub_sources(monkeypatch, {}, {"5368 PAN AMERICAN FWY NE": [
        {"lat": "35.175", "lon": "-106.585", "address": {"road": "Pan American Freeway Northeast"}},
    ]})
    assert geocode_mod.geocode_one("5368 PAN AMERICAN FWY NE", s).source == "no_match"


def test_quadrant_typo_confirmed_by_both_sources_is_kept(monkeypatch):
    # Wyoming Blvd only exists in the NE; the report's "NW" is a typo.
    s = _stub_sources(
        monkeypatch,
        {"4400 WYOMING BLVD NW": [_census_match(35.1290, -106.5507, "4400 WYOMING BLVD NE, ALBUQUERQUE, NM, 87111")]},
        {"4400 WYOMING BLVD NW": [_osm_hit(35.1291, -106.5506, "4400", "Wyoming Boulevard Northeast")]},
    )
    r = geocode_mod.geocode_one("4400 WYOMING BLVD NW", s)
    assert r.source == "census" and r.confidence == 0.4
    assert r.publishable


def test_wrong_quadrant_without_confirmation_is_not_published():
    r = geocode_mod.GeocodeResult("4100 CENTRAL AVE SW", 35.079, -106.597, source="census", confidence=1.0)
    assert r.in_bbox and not r.publishable


def test_quadrant_check_follows_the_dividing_lines():
    w = geocode_mod.wrong_side
    assert not w("SW", 35.0953, -106.6742)   # 2500 Central SW, where Central bends north at Old Town
    assert not w("NW", 35.19, -106.625)      # North Valley NW, east of downtown's longitude
    assert w("NE", 35.0905, -106.6800)       # west of the river is never NE
