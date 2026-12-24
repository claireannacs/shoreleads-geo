"""osm_extract.py: filtering of local .osm/.osm.pbf files with pyosmium.

Unit tests use duck-typed fakes; integration-style tests run the real
`apply_file` on small synthetic .osm XML fixtures, which osmium reads the same
way as .osm.pbf.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pandas as pd
import pytest
from shapely.geometry import Polygon

from src.common import osm_extract

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "osm_sample.osm"
WATER_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "osm_water_sample.osm"
)


# --- _TaggedWayHandler.way(): unit-level, duck-typed fakes -----------------


class _FakeWay:
    """Duck-types just enough of osmium.osm.Way for way()'s tag/is_closed
    checks — never passed into real geometry-building code in these tests,
    since _way_polygon is monkeypatched where it matters.
    """

    def __init__(self, id_: int, tags: dict, closed: bool = True):
        self.id = id_
        self.tags = tags
        self._closed = closed

    def is_closed(self) -> bool:
        return self._closed


_SQUARE = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])


def _raise_degenerate(way):
    raise RuntimeError("degenerate ring")


def test_way_skips_untagged_way() -> None:
    handler = osm_extract._TaggedWayHandler()
    handler.way(_FakeWay(1, {"highway": "residential"}))
    assert handler.records == []


def test_way_skips_open_way_even_if_tagged() -> None:
    handler = osm_extract._TaggedWayHandler()
    handler.way(_FakeWay(1, {"building": "shed"}, closed=False))
    assert handler.records == []


def test_way_skips_and_logs_a_failed_geometry(monkeypatch, caplog) -> None:
    """A geometry failure skips that way, with a trace, instead of aborting."""
    monkeypatch.setattr(osm_extract, "_way_polygon", _raise_degenerate)
    handler = osm_extract._TaggedWayHandler()
    with caplog.at_level(logging.WARNING, logger="src.common.osm_extract"):
        handler.way(_FakeWay(42, {"building": "house"}))
    assert handler.records == []
    assert any(re.search(r"\bway 42\b", r.getMessage()) for r in caplog.records)


def test_way_does_not_swallow_programming_errors(monkeypatch) -> None:
    def broken(way):
        raise AttributeError("no such method")

    monkeypatch.setattr(osm_extract, "_way_polygon", broken)
    with pytest.raises(AttributeError):
        osm_extract._TaggedWayHandler().way(_FakeWay(1, {"building": "house"}))


@pytest.mark.parametrize(
    "refs",
    [(1, 2, 999, 1), (1, 2, 1), (1, 1)],
    ids=["missing-node", "two-point-ring", "single-point"],
)
def test_malformed_way_is_skipped_and_valid_one_kept(tmp_path, refs) -> None:
    """Real pyosmium errors, not simulated ones."""
    nodes = "".join(
        f'<node id="{i}" lat="{lat}" lon="{lon}"/>'
        for i, lat, lon in [(1, 43, -79), (2, 43.1, -79), (3, 43.1, -79.1)]
    )

    def way(id_, way_refs):
        nds = "".join(f'<nd ref="{r}"/>' for r in way_refs)
        return f'<way id="{id_}">{nds}<tag k="building" v="house"/></way>'

    path = tmp_path / "malformed.osm"
    path.write_text(
        f'<osm version="0.6">{nodes}{way(1, refs)}{way(2, (1, 2, 3, 1))}</osm>'
    )
    assert list(osm_extract.extract_building_landuse(path)["osm_id"]) == [2]


def test_way_records_building_and_landuse_independently(monkeypatch) -> None:
    monkeypatch.setattr(osm_extract, "_way_polygon", lambda w: _SQUARE)
    handler = osm_extract._TaggedWayHandler()
    handler.way(_FakeWay(1, {"building": "house"}))
    handler.way(_FakeWay(2, {"landuse": "residential"}))
    handler.way(_FakeWay(3, {"building": "house", "landuse": "residential"}))

    tags = {r["osm_id"]: (r["building"], r["landuse"]) for r in handler.records}
    assert tags == {
        1: ("house", None),
        2: (None, "residential"),
        3: ("house", "residential"),
    }


def test_way_passes_through_building_no_verbatim(monkeypatch) -> None:
    """building=no is an explicit negative assertion, not an absent tag."""
    monkeypatch.setattr(osm_extract, "_way_polygon", lambda w: _SQUARE)
    handler = osm_extract._TaggedWayHandler()
    handler.way(_FakeWay(1, {"building": "no"}))
    assert handler.records[0]["building"] == "no"


# --- extract_building_landuse: real osmium.apply_file wiring ---------------


def test_extract_building_landuse_returns_only_tagged_closed_ways() -> None:
    gdf = osm_extract.extract_building_landuse(FIXTURE)

    # Way 104 (untagged), 105 (open, tagged), and 900 (untagged way whose
    # only tag lives on relation 200, which is deliberately unhandled) must
    # all be absent. 107 (building=no) IS present — see the pass-through
    # test above.
    assert set(gdf["osm_id"]) == {100, 101, 102, 103, 106, 107}


def test_extract_building_landuse_relation_tag_does_not_leak_onto_member_way() -> None:
    """Locks in the documented "ways only, not relations" scope decision —
    way 900 carries no tags of its own; only relation 200 (unhandled) does.
    """
    gdf = osm_extract.extract_building_landuse(FIXTURE)
    assert 900 not in set(gdf["osm_id"])


def test_extract_building_landuse_field_values() -> None:
    gdf = osm_extract.extract_building_landuse(FIXTURE)
    by_id = gdf.set_index("osm_id")

    assert by_id.loc[100, "building"] == "house"
    assert pd.isna(by_id.loc[100, "landuse"])
    assert by_id.loc[101, "building"] == "apartments"
    assert by_id.loc[102, "building"] == "yes"
    assert pd.isna(by_id.loc[103, "building"])
    assert by_id.loc[103, "landuse"] == "residential"
    # Way 106: both tags on the same way.
    assert by_id.loc[106, "building"] == "house"
    assert by_id.loc[106, "landuse"] == "residential"
    # Way 107: passed through verbatim, not filtered/reinterpreted.
    assert by_id.loc[107, "building"] == "no"
    assert pd.isna(by_id.loc[107, "landuse"])


def test_extract_building_landuse_geometry_is_valid_and_wgs84() -> None:
    gdf = osm_extract.extract_building_landuse(FIXTURE)
    assert gdf.crs.to_epsg() == 4326
    assert (gdf.geometry.geom_type == "Polygon").all()
    assert gdf.geometry.is_valid.all()
    # is_valid alone wouldn't catch a construction bug that collapses a
    # polygon to near-zero area in some Shapely versions.
    assert (gdf.geometry.area > 0).all()


def test_extract_building_landuse_empty_file_returns_empty_geodataframe(
    tmp_path,
) -> None:
    """A real edge case, not just theoretical: a rural extract clipped to a
    tiny bbox could plausibly have zero tagged buildings. An empty
    `handler.records` list has no "geometry" key to construct a geometry
    column from — worth confirming this doesn't raise.
    """
    empty_osm = tmp_path / "empty.osm"
    empty_osm.write_text('<?xml version="1.0"?><osm version="0.6"></osm>')

    gdf = osm_extract.extract_building_landuse(empty_osm)

    assert len(gdf) == 0
    assert list(gdf.columns) == ["osm_id", "building", "landuse", "geometry"]
    assert gdf.crs.to_epsg() == 4326


def test_extract_building_landuse_raises_on_malformed_file(tmp_path) -> None:
    """A truncated/corrupted file (e.g. a network hiccup mid-download of a
    real regional .osm.pbf) is a realistic failure mode distinct from
    "legitimately empty" — must raise clearly, not silently return an
    empty or wrong result. What matters is that *something*
    raises, whichever exception type pyosmium uses.
    """
    corrupt = tmp_path / "corrupt.osm"
    corrupt.write_text(
        '<?xml version="1.0"?><osm version="0.6"><way id="1">'
    )  # truncated

    with pytest.raises(Exception):  # noqa: B017
        osm_extract.extract_building_landuse(corrupt)


# --- extract_water_polygons: the ways-only/relations gap -------------------


def test_water_way_skips_untagged_member_way() -> None:
    """Way 300/301 in the fixture (below) individually carry no
    natural=water tag — the relation does. Isolates *why* the relation-
    modeled lake is absent from the full-file test below: this confirms
    the skip happens specifically because of missing direct tagging, not
    some unrelated failure (a coordinate-parsing issue, a misfiring
    closed-way check) that happens to produce the same empty result.
    """
    handler = osm_extract._WaterWayHandler()
    handler.way(_FakeWay(300, {}))  # no tags at all, as in the fixture
    assert handler.records == []


def test_extract_water_polygons_extracts_directly_tagged_way() -> None:
    """A simple way directly tagged natural=water (e.g. a small pond) —
    the case this extractor handles correctly.
    """
    gdf = osm_extract.extract_water_polygons(WATER_FIXTURE)
    pond = gdf[gdf["osm_id"] == 200].iloc[0]
    assert pond["name"] == "Test Pond"
    # No water=* sub-tag set on this fixture way (only natural=water) —
    # confirms the nullable column reads through as null, not a crash or
    # a stray default value.
    assert pd.isna(pond["water"])
    assert pond.geometry.geom_type == "Polygon"


def test_extract_water_polygons_known_gap_relation_modeled_lake_not_assembled() -> None:
    """Documents, via a failing-by-design assertion, the ways-only gap
    described in _WaterWayHandler's docstring: "Test Lake" in the
    fixture is modeled as a multipolygon relation (outer ring + island
    inner-ring hole), with the natural=water/name tags on the relation,
    not either member way — the real-world OSM convention. The unit-level
    test above isolates *why*; this proves it holds through the real
    osmium.apply_file wiring end-to-end.

    This test should be rewritten to assert *correct* assembly (the lake
    present, with its island hole) the day proper area-assembly
    (osmium.area.MultipolygonManager or FileProcessor(...).with_areas())
    replaces the ways-only approach — not deleted, flipped.
    """
    gdf = osm_extract.extract_water_polygons(WATER_FIXTURE)
    assert set(gdf["osm_id"]) == {200}  # only the directly-tagged pond; 300/301 absent
