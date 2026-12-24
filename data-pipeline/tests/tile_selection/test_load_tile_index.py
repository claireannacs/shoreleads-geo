"""load_tile_index.py: assignment by overlap area, tie warnings, blank tile names,
and an upsert that must not overwrite is_built_up.

Most tests use small inline shapes with exact overlap ratios. One runs end to
end on the synthetic fixture files.
"""

from __future__ import annotations

import logging
from pathlib import Path

import geopandas as gpd
import pytest
from geoalchemy2.shape import from_shape, to_shape
from shapely.geometry import Polygon
from sqlalchemy.dialects import postgresql as pg_dialect

from src.common import config
from src.common.tables import tile_index
from src.tile_selection import load_municipalities as lm
from src.tile_selection import load_tile_index as lti

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _box(x0: float, y0: float, x1: float, y1: float) -> Polygon:
    return Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


# A clear (~64%/36%) muni2/muni1 split — reused wherever the test needs an
# unambiguous winner, distinct from the exact-50/50 shapes used for the
# near-tie tests below. Keeping these visually distinct on purpose: a test
# whose real purpose is unrelated to tie-breaking (e.g. "is geometry
# preserved?") shouldn't accidentally also exercise tie-break
# nondeterminism just because its shape happened to split evenly.
_CLEAR_SPLIT_TILE = _box(0.5, 0.6, 1.9, 0.8)  # muni1: 0.5*0.2=0.10; muni2: 0.9*0.2=0.18
_EXACT_TIE_TILE = _box(0.7, 0.2, 1.3, 0.4)  # muni1: 0.3*0.2=0.06; muni2: 0.3*0.2=0.06


@pytest.fixture
def municipalities_gdf() -> gpd.GeoDataFrame:
    """Muni 1 and Muni 2 share the edge x=1 (for straddle tests); Muni 3 is
    isolated, far away.
    """
    return gpd.GeoDataFrame(
        {"municipality_id": [1, 2, 3]},
        geometry=[_box(0, 0, 1, 1), _box(1, 0, 2, 1), _box(5, 5, 6, 6)],
        crs="EPSG:4326",
    )


def _tiles_gdf(rows: list[dict]) -> gpd.GeoDataFrame:
    """rows: list of {"Name": str|None, "geometry": Polygon}."""
    return gpd.GeoDataFrame(rows, crs="EPSG:4326")


# --- assign_municipality ---------------------------------------------------


def test_assign_municipality_clear_winner(municipalities_gdf) -> None:
    tiles = _tiles_gdf([{"Name": "tile-A", "geometry": _box(0.2, 0.2, 0.4, 0.4)}])
    assigned = lti.assign_municipality(tiles, municipalities_gdf)
    assert len(assigned) == 1
    assert assigned.iloc[0]["municipality_id"] == 1


def test_assign_municipality_drops_tiles_outside_all_municipalities(
    municipalities_gdf,
) -> None:
    tiles = _tiles_gdf([{"Name": "tile-outside", "geometry": _box(10, 10, 10.2, 10.2)}])
    assigned = lti.assign_municipality(tiles, municipalities_gdf)
    assert assigned.empty


def test_assign_municipality_keeps_full_original_tile_geometry(
    municipalities_gdf,
) -> None:
    """The winning row's geometry must be the tile's own full footprint,
    not the municipality-clipped overlay piece used to compare areas.
    Uses the clear-split shape deliberately, not a tied one — this
    property is unrelated to tie-breaking, and shouldn't be entangled
    with it.
    """
    tiles = _tiles_gdf([{"Name": "tile-clear-split", "geometry": _CLEAR_SPLIT_TILE}])
    assigned = lti.assign_municipality(tiles, municipalities_gdf)
    assert assigned.iloc[0].geometry.equals(_CLEAR_SPLIT_TILE)


def test_assign_municipality_picks_clear_majority_overlap(municipalities_gdf) -> None:
    """~64%/36% split (muni2/muni1) — a clear winner, not a near-tie."""
    tiles = _tiles_gdf([{"Name": "tile-clear-split", "geometry": _CLEAR_SPLIT_TILE}])
    assigned = lti.assign_municipality(tiles, municipalities_gdf)
    assert assigned.iloc[0]["municipality_id"] == 2


def test_assign_municipality_logs_warning_on_near_tie(
    municipalities_gdf, caplog
) -> None:
    """Exactly 50/50 split between muni1/muni2 — must log a warning naming
    the tile, and must still assign it to *some* municipality (not drop it).
    """
    tiles = _tiles_gdf([{"Name": "tile-near-tie", "geometry": _EXACT_TIE_TILE}])
    with caplog.at_level(logging.WARNING, logger="src.tile_selection.load_tile_index"):
        assigned = lti.assign_municipality(tiles, municipalities_gdf)
    assert len(assigned) == 1
    assert assigned.iloc[0]["municipality_id"] in (1, 2)
    assert any("tile-near-tie" in r.getMessage() for r in caplog.records)


def test_assign_municipality_does_not_warn_on_clear_split(
    municipalities_gdf, caplog
) -> None:
    tiles = _tiles_gdf([{"Name": "tile-clear-split", "geometry": _CLEAR_SPLIT_TILE}])
    with caplog.at_level(logging.WARNING, logger="src.tile_selection.load_tile_index"):
        lti.assign_municipality(tiles, municipalities_gdf)
    assert not any("tile-clear-split" in r.getMessage() for r in caplog.records)


def test_assign_municipality_handles_null_name_without_dropping_tile(
    municipalities_gdf,
) -> None:
    """The internal join key is a positional row id, not Name — a tile
    with a missing Name must still be correctly assigned to the *right*
    municipality, not silently lost the way a naive groupby("Name") would
    lose it (pandas drops NaN group keys by default).
    """
    tiles = _tiles_gdf(
        [
            {"Name": None, "geometry": _box(0.2, 0.2, 0.4, 0.4)},  # inside muni1
            {
                "Name": "tile-with-name",
                "geometry": _box(5.2, 5.2, 5.4, 5.4),
            },  # inside muni3
        ]
    )
    assigned = lti.assign_municipality(tiles, municipalities_gdf)
    # isna(), not `is None`: pandas may represent a missing string as NaN.
    unnamed = assigned[assigned["Name"].isna()]
    named = assigned[assigned["Name"] == "tile-with-name"]
    assert list(unnamed["municipality_id"]) == [1]
    assert list(named["municipality_id"]) == [3]


def test_assign_municipality_and_build_rows_against_real_fixture_files() -> None:
    """End to end on the checked-in synthetic fixtures, including a JSON `null`
    tile name. Municipality IDs are assigned locally; no database is used.
    """
    municipality_rows = lm.build_rows(
        gpd.read_file(FIXTURES_DIR / "municipal_boundary_sample.geojson")
    )
    municipalities_gdf = gpd.GeoDataFrame(
        [
            {
                "municipality_id": i,
                "name": row["name"],
                "geometry": to_shape(row["geometry"]),
            }
            for i, row in enumerate(municipality_rows, start=1)
        ],
        crs="EPSG:4326",
    )
    municipality_id_by_name = dict(
        zip(
            municipalities_gdf["name"],
            municipalities_gdf["municipality_id"],
            strict=True,
        )
    )

    tiles_gdf = gpd.read_file(FIXTURES_DIR / "scoop_2023_tile_index_sample.geojson")
    assigned = lti.assign_municipality(tiles_gdf, municipalities_gdf)

    by_fid = {r["FID"]: r for r in assigned.to_dict("records")}
    assert by_fid[1]["municipality_id"] == municipality_id_by_name["Burlington"]
    assert by_fid[2]["municipality_id"] == municipality_id_by_name["Burlington"]
    assert by_fid[3]["municipality_id"] == municipality_id_by_name["Oakville"]
    assert (
        by_fid[4]["municipality_id"] == municipality_id_by_name["Niagara-on-the-Lake"]
    )
    assert (
        by_fid[5]["municipality_id"] == municipality_id_by_name["Niagara-on-the-Lake"]
    )
    assert 6 not in by_fid  # outside all target municipalities -- dropped

    rows = lti.build_rows(assigned)
    niagara_id = municipality_id_by_name["Niagara-on-the-Lake"]
    source_ids = {
        r["source_tile_id"] for r in rows if r["municipality_id"] == niagara_id
    }
    assert None in source_ids  # tile 5's real JSON `null` Name survived the round trip
    assert "1kmTEST0004" in source_ids  # tile 4's real Name string


# --- build_rows --------------------------------------------------------


def test_build_rows_converts_missing_name_to_none() -> None:
    assigned = gpd.GeoDataFrame(
        {"Name": [None], "municipality_id": [1]},
        geometry=[_box(0, 0, 1, 1)],
        crs="EPSG:4326",
    )
    rows = lti.build_rows(assigned)
    assert rows[0]["source_tile_id"] is None


def test_build_rows_sets_tile_project_and_is_built_up_default() -> None:
    assigned = gpd.GeoDataFrame(
        {"Name": ["tile-A"], "municipality_id": [1]},
        geometry=[_box(0, 0, 1, 1)],
        crs="EPSG:4326",
    )
    rows = lti.build_rows(assigned)
    assert rows[0]["tile_project"] == config.TILE_PROJECT
    assert rows[0]["is_built_up"] is False


def test_build_rows_returns_empty_list_for_empty_input() -> None:
    empty = gpd.GeoDataFrame(
        {"Name": [], "municipality_id": []}, geometry=[], crs="EPSG:4326"
    )
    assert lti.build_rows(empty) == []


def test_build_rows_raises_on_missing_crs() -> None:
    no_crs = gpd.GeoDataFrame(
        {"Name": ["tile-A"], "municipality_id": [1]},
        geometry=[_box(0, 0, 1, 1)],
        crs=None,
    )
    with pytest.raises(ValueError, match="no CRS"):
        lti.build_rows(no_crs)


# --- upsert: statement shape (no DB) ----------------------------------


def test_build_upsert_stmt_excludes_is_built_up_from_conflict_update() -> None:
    """The one thing this statement must NOT do: clobber is_built_up on
    conflict. Another step computes that field, and re-running this loader
    must not reset it to False. geometry/municipality_id ARE expected to
    update; is_built_up must not appear in the SET clause at all.
    """
    rows = [
        {
            "tile_project": "SCOOP-2023",
            "source_tile_id": "1kmTEST",
            "geometry": from_shape(_box(0, 0, 1, 1), srid=4326),
            "municipality_id": 1,
            "is_built_up": False,
        }
    ]
    stmt = lti._build_upsert_stmt(rows)
    compiled = str(stmt.compile(dialect=pg_dialect.dialect()))
    assert "ON CONFLICT (tile_project, source_tile_id)" in compiled
    assert "DO UPDATE SET" in compiled
    assert "geometry" in compiled
    assert "municipality_id" in compiled
    # Only the SET clause must exclude it — it still appears once, in the
    # INSERT's own column/VALUES list, which is correct and expected.
    set_clause = compiled.split("DO UPDATE SET", 1)[1]
    assert "is_built_up" not in set_clause


def test_upsert_noop_on_empty_rows() -> None:
    lti.upsert(engine=None, rows=[])  # must not raise, must not touch engine


@pytest.mark.integration
def test_upsert_preserves_is_built_up_and_writes_correct_srid() -> None:
    """End-to-end proof against a real DB: insert a tile, simulate
    another step setting is_built_up=True, then re-run this
    loader's upsert for the same tile. is_built_up must still be True
    afterward, not reset to False.

    Seeds its own throwaway municipality row rather than assuming any
    municipality_id already exists.
    """
    from sqlalchemy import delete, func, select, update

    from src.common.db import get_engine
    from src.common.tables import municipalities

    engine = get_engine()
    municipality_name = "TestMunicipality_load_tile_index_pytest"
    source_tile_id = "1kmTEST_pytest"

    with engine.begin() as conn:
        municipality_id = conn.execute(
            municipalities.insert()
            .values(
                name=municipality_name,
                geometry=from_shape(_box(0, 0, 1, 1), srid=4326),
                is_active=False,
                has_water_extent=False,
            )
            .returning(municipalities.c.id)
        ).scalar_one()

    row = {
        "tile_project": "SCOOP-2023",
        "source_tile_id": source_tile_id,
        "geometry": from_shape(_box(0, 0, 0.001, 0.001), srid=4326),
        "municipality_id": municipality_id,
        "is_built_up": False,
    }

    try:
        lti.upsert(engine, [row])
        with engine.begin() as conn:
            conn.execute(
                update(tile_index)
                .where(tile_index.c.source_tile_id == source_tile_id)
                .values(is_built_up=True)
            )
        lti.upsert(engine, [row])  # re-run with the loader's own default (False)
        with engine.connect() as conn:
            result = conn.execute(
                select(tile_index.c.is_built_up).where(
                    tile_index.c.source_tile_id == source_tile_id
                )
            ).fetchone()
            srid = conn.execute(
                select(func.ST_SRID(tile_index.c.geometry)).where(
                    tile_index.c.source_tile_id == source_tile_id
                )
            ).scalar_one()
        assert result.is_built_up is True
        assert srid == 4326
    finally:
        # tile_index row first: no ON DELETE CASCADE on its FK to
        # municipalities, so deleting the municipality first would fail.
        with engine.begin() as conn:
            conn.execute(
                delete(tile_index).where(tile_index.c.source_tile_id == source_tile_id)
            )
            conn.execute(
                delete(municipalities).where(municipalities.c.name == municipality_name)
            )
