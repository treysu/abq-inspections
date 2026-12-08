"""Tests for geocode.py. All Census API calls are mocked — no network
access here, since we already have a live smoke test (run manually via
`python -m abq_inspections.geocode`) that exercises the real endpoint."""
from abq_inspections import geocode as geocode_mod


def _stub_query(monkeypatch, responses: dict[str, dict]):
    """responses maps address_norm -> a canned GeocodeResult, and tracks
    how many times each address was actually queried."""
    calls: list[str] = []

    def fake_query_census(address_norm, session, timeout=20):
        calls.append(address_norm)
        return responses[address_norm]

    monkeypatch.setattr(geocode_mod, "query_census", fake_query_census)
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
