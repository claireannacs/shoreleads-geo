"""load_municipalities.py: filtering, dissolving, the missing-name guard, upsert.

Uses the synthetic municipal_boundary_sample.geojson fixture (three targets
plus a non-target control), and inline GeoDataFrames for other edge cases.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pytest
from geoalchemy2.shape import from_shape, to_shape
from shapely.geometry import MultiPolygon, Point, Polygon
from sqlalchemy import delete, func, select
from sqlalchemy.dialects import postgresql as pg_dialect

from src.common.tables import municipalities
from src.tile_selection import load_municipalities as lm

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "municipal_boundary_sample.geojson"
)


def _load_fixture() -> gpd.GeoDataFrame:
    return gpd.read_file(FIXTURE)


# --- filter_targets ------------------------------------------------------


def test_filter_targets_excludes_non_target_municipality() -> None:
    filtered = lm.filter_targets(_load_fixture())
    assert "Milton" not in set(filtered[lm.NAME_COLUMN])


def test_filter_targets_keeps_all_extent_type_rows_for_targets() -> None:
    """Niagara-on-the-Lake has 3 source rows (Mainland/Water/Islands) — filter_targets
    keeps all of them; it's build_rows that later separates geometry from
    the has_water_extent flag.
    """
    filtered = lm.filter_targets(_load_fixture())
    niagara_rows = filtered[filtered[lm.NAME_COLUMN] == "Niagara-on-the-Lake"]
    assert len(niagara_rows) == 3


# --- build_rows: dissolve, Water exclusion, has_water_extent --------------


def test_build_rows_returns_one_row_per_target_municipality() -> None:
    rows = lm.build_rows(_load_fixture())
    assert {r["name"] for r in rows} == {
        "Burlington",
        "Oakville",
        "Niagara-on-the-Lake",
    }


def test_build_rows_sets_is_active_true_for_every_row() -> None:
    """A regression dropping
    the key or flipping it False for one municipality must not pass
    silently just because name/geometry/has_water_extent look right.
    """
    rows = lm.build_rows(_load_fixture())
    assert all(row["is_active"] is True for row in rows)


def test_build_rows_has_water_extent_only_for_niagara() -> None:
    rows = {r["name"]: r for r in lm.build_rows(_load_fixture())}
    assert rows["Niagara-on-the-Lake"]["has_water_extent"] is True
    assert rows["Burlington"]["has_water_extent"] is False
    assert rows["Oakville"]["has_water_extent"] is False


def test_build_rows_geometry_is_always_multipolygon() -> None:
    """Burlington/Oakville each have only one Mainland row — dissolve() would
    return a bare Polygon for those, not a MultiPolygon; build_rows must
    normalize it, since municipalities.geometry is declared MULTIPOLYGON.
    """
    rows = lm.build_rows(_load_fixture())
    for row in rows:
        assert to_shape(row["geometry"]).geom_type == "MultiPolygon"


def test_build_rows_excludes_water_extent_from_geometry() -> None:
    """A point inside OGF_ID 1004 (Niagara-on-the-Lake's Water polygon,
    -79.05..-79.00 / 43.20..43.27) but outside OGF_ID 1005 (Islands,
    -79.015..-79.005 / 43.235..43.245) must NOT be contained in
    Niagara-on-the-Lake's final geometry — the whole point of excluding Water
    .
    """
    rows = {r["name"]: r for r in lm.build_rows(_load_fixture())}
    water_only_point = Point(-79.025, 43.23)
    assert not to_shape(rows["Niagara-on-the-Lake"]["geometry"]).contains(
        water_only_point
    )


def test_build_rows_includes_islands_in_geometry() -> None:
    """A point inside OGF_ID 1005 (Niagara-on-the-Lake's disjoint Islands polygon)
    must BE contained — islands have a real, unambiguous municipal owner,
    unlike open water.
    """
    rows = {r["name"]: r for r in lm.build_rows(_load_fixture())}
    island_point = Point(-79.01, 43.24)
    assert to_shape(rows["Niagara-on-the-Lake"]["geometry"]).contains(island_point)


def test_build_rows_includes_mainland_in_geometry() -> None:
    """A point inside OGF_ID 1003 (Niagara-on-the-Lake's Mainland polygon)."""
    rows = {r["name"]: r for r in lm.build_rows(_load_fixture())}
    mainland_point = Point(-79.10, 43.23)
    assert to_shape(rows["Niagara-on-the-Lake"]["geometry"]).contains(mainland_point)


def test_build_rows_returns_empty_list_when_no_target_rows_present() -> None:
    non_target_only = gpd.GeoDataFrame(
        {
            lm.NAME_COLUMN: ["Milton"],
            lm.EXTENT_TYPE_COLUMN: ["Mainland"],
        },
        geometry=[Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])],
        crs="EPSG:4326",
    )
    assert lm.build_rows(non_target_only) == []


def test_build_rows_raises_on_missing_crs() -> None:
    no_crs = gpd.GeoDataFrame(
        {
            lm.NAME_COLUMN: ["Burlington"],
            lm.EXTENT_TYPE_COLUMN: ["Mainland"],
        },
        geometry=[Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])],
        crs=None,
    )
    with pytest.raises(ValueError, match="no CRS"):
        lm.build_rows(no_crs)


# --- validate_all_targets_found ---------------------------------------------


def test_validate_all_targets_found_passes_when_all_present() -> None:
    gdf = _load_fixture()
    rows = lm.build_rows(gdf)
    lm.validate_all_targets_found(gdf, rows)  # must not raise


def test_validate_all_targets_found_raises_when_not_in_source_at_all() -> None:
    gdf = _load_fixture()
    gdf_missing_oakville = gdf[gdf[lm.NAME_COLUMN] != "Oakville"]
    rows = lm.build_rows(gdf_missing_oakville)
    with pytest.raises(RuntimeError, match="not present in source at all"):
        lm.validate_all_targets_found(gdf_missing_oakville, rows)


def test_validate_all_targets_found_distinguishes_water_only_from_missing() -> None:
    """A municipality present in the source but with only a Water row (no
    Mainland/Islands) is a different, more specific diagnosis than "not in
    the source at all" — and must name only the affected municipality, not
    read as a generic message that happens to also match a healthy one.
    """
    water_only_niagara = gpd.GeoDataFrame(
        {
            lm.NAME_COLUMN: ["Burlington", "Oakville", "Niagara-on-the-Lake"],
            lm.EXTENT_TYPE_COLUMN: ["Mainland", "Mainland", "Water"],
        },
        geometry=[
            Polygon(
                [(-79.84, 43.31), (-79.78, 43.31), (-79.78, 43.36), (-79.84, 43.36)]
            ),
            Polygon(
                [(-79.73, 43.42), (-79.63, 43.42), (-79.63, 43.49), (-79.73, 43.49)]
            ),
            Polygon(
                [(-79.05, 43.20), (-79.00, 43.20), (-79.00, 43.27), (-79.05, 43.27)]
            ),
        ],
        crs="EPSG:4326",
    )
    rows = lm.build_rows(water_only_niagara)
    with pytest.raises(RuntimeError) as exc_info:
        lm.validate_all_targets_found(water_only_niagara, rows)
    message = str(exc_info.value)
    assert "only Water?" in message
    assert "Niagara-on-the-Lake" in message
    # The diagnosis must not blame the healthy municipalities.
    diagnosis = message.split("present in source but had no", 1)[1]
    assert "Burlington" not in diagnosis
    assert "Oakville" not in diagnosis


# --- upsert: statement shape (no DB) + real atomic-update (integration) ---


def _tiny_multipolygon(offset: float) -> MultiPolygon:
    return MultiPolygon(
        [Polygon([(offset, 0), (offset + 1, 0), (offset + 1, 1), (offset, 1)])]
    )


def test_build_upsert_stmt_is_a_single_on_conflict_do_update() -> None:
    """Calls the actual function upsert() delegates to (_build_upsert_stmt),
    not a hand-rebuilt lookalike — pinned to the real implementation, so a
    bug there (wrong index_elements, a column dropped from set_, or a
    revert to a SELECT-then-branch pattern) would actually fail this test.
    """
    rows = [
        {
            "name": "TestMunicipality",
            "geometry": from_shape(_tiny_multipolygon(0), srid=4326),
            "is_active": True,
            "has_water_extent": False,
        }
    ]
    stmt = lm._build_upsert_stmt(rows)
    compiled = str(stmt.compile(dialect=pg_dialect.dialect()))
    assert "ON CONFLICT (name)" in compiled
    assert "DO UPDATE SET" in compiled
    assert "geometry" in compiled
    assert "is_active" in compiled
    assert "has_water_extent" in compiled


def test_upsert_noop_on_empty_rows() -> None:
    """upsert([]) must not attempt to build/execute a statement with an
    empty VALUES list, which INSERT doesn't support.
    """
    lm.upsert(engine=None, rows=[])  # must not raise, must not touch engine


@pytest.mark.integration
def test_upsert_updates_existing_row_on_conflict_without_duplicating() -> None:
    """Proves the atomic ON CONFLICT actually behaves as intended against a
    real, Alembic-migrated Postgres: a second upsert() call for the same
    name updates the existing row rather than duplicating it.
    """
    from src.common.db import get_engine

    engine = get_engine()
    name = "TestMunicipalityXYZ_pytest"
    row_v1 = {
        "name": name,
        "geometry": from_shape(_tiny_multipolygon(0), srid=4326),
        "is_active": True,
        "has_water_extent": False,
    }
    row_v2 = {**row_v1, "has_water_extent": True}

    try:
        lm.upsert(engine, [row_v1])
        lm.upsert(engine, [row_v2])
        with engine.connect() as conn:
            results = conn.execute(
                select(municipalities).where(municipalities.c.name == name)
            ).fetchall()
        assert len(results) == 1  # not duplicated
        assert results[0].has_water_extent is True  # updated, not left at v1
    finally:
        with engine.begin() as conn:
            conn.execute(delete(municipalities).where(municipalities.c.name == name))


@pytest.mark.integration
def test_upsert_writes_correct_srid() -> None:
    """build_rows() output must be stored as SRID 4326, not 0."""
    from src.common.db import get_engine

    engine = get_engine()
    name = "TestMunicipalitySRID_pytest"
    row = {**lm.build_rows(_load_fixture())[0], "name": name}
    try:
        lm.upsert(engine, [row])
        with engine.connect() as conn:
            srid = conn.execute(
                select(func.ST_SRID(municipalities.c.geometry)).where(
                    municipalities.c.name == name
                )
            ).scalar_one()
        assert srid == 4326
    finally:
        with engine.begin() as conn:
            conn.execute(delete(municipalities).where(municipalities.c.name == name))
