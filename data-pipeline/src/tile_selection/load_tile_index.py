"""Load the SCOOP 2023 tile index into `tile_index`.

Each tile is assigned to the target municipality it overlaps most. The source
publishes one index file per UTM zone; pass several `--input` paths if needed.

Run load_municipalities.py first: municipality polygons come from the database.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import geopandas as gpd
import pandas as pd
from geoalchemy2.shape import from_shape
from sqlalchemy import Engine
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.common import config, geo
from src.common.db import get_engine
from src.common.queries import load_target_municipalities_gdf
from src.common.tables import tile_index

logger = logging.getLogger(__name__)

# The source layer's tile name. The source allows it to be blank.
SOURCE_ID_COLUMN = "Name"


def assign_municipality(
    tiles_gdf: gpd.GeoDataFrame, municipalities_gdf: gpd.GeoDataFrame
) -> gpd.GeoDataFrame:
    """One row per tile overlapping a target municipality, assigned by area.

    Tiles overlapping none are dropped, and near-even splits log a warning.
    Joins on a positional row id because pandas' groupby drops NaN keys, which
    would lose tiles with a blank name. Each result keeps the tile's full
    footprint, not the clipped overlap piece.
    """
    tiles = tiles_gdf.reset_index(drop=True).copy()
    tiles["_tile_row_id"] = tiles.index

    overlay = gpd.overlay(
        tiles[["_tile_row_id", "geometry"]],
        municipalities_gdf[["municipality_id", "geometry"]],
        how="intersection",
        keep_geom_type=False,
    )
    if overlay.empty:
        return tiles.iloc[0:0].drop(columns="_tile_row_id")

    # Measure areas in a metric CRS, one municipality at a time: a GeoDataFrame
    # has a single .crs, so pooling pieces from different UTM zones would
    # mislabel coordinates. Only the resulting numbers are combined. If one
    # municipality's tiles span two zones, to_utm() raises rather than
    # mis-assigning them; supporting that would need per-tile reprojection.
    area_pieces = [
        geo.to_utm(group).geometry.area
        for _, group in overlay.groupby("municipality_id")
    ]
    overlay["_overlap_area_m2"] = pd.concat(area_pieces)

    # Stable sort, so an exact tie resolves the same way on every run.
    overlay_sorted = overlay.sort_values(
        "_overlap_area_m2", ascending=False, kind="stable"
    )
    for tile_row_id, group in overlay_sorted.groupby("_tile_row_id"):
        if len(group) < 2:
            continue
        winner_area, runner_up_area = group["_overlap_area_m2"].iloc[:2]
        total = winner_area + runner_up_area
        if total <= 0:
            continue
        winner_share = winner_area / total
        if winner_share < 0.5 + config.TILE_MUNICIPALITY_NEAR_TIE_MARGIN / 2:
            source_id = tiles.loc[tile_row_id].get(SOURCE_ID_COLUMN)
            logger.warning(
                "Tile %s split ~%.0f%%/%.0f%% between municipalities — "
                "near-tie, assigned by largest overlap area.",
                source_id if pd.notna(source_id) else f"row {tile_row_id}",
                winner_share * 100,
                (1 - winner_share) * 100,
            )

    winners = overlay_sorted.drop_duplicates(subset="_tile_row_id", keep="first")[
        ["_tile_row_id", "municipality_id"]
    ]
    assigned = tiles.merge(
        winners, on="_tile_row_id", how="inner"
    )  # inner drops non-overlapping tiles
    return assigned.drop(columns="_tile_row_id")


def build_rows(assigned_gdf: gpd.GeoDataFrame) -> list[dict]:
    """One database row per assigned tile. Raises if the input has no CRS."""
    if assigned_gdf.empty:
        return []
    if assigned_gdf.crs is None:
        raise ValueError(
            "Tile index source file has no CRS — refusing to assume WGS84. "
            "Confirm the input is valid GeoJSON."
        )
    if str(assigned_gdf.crs) != config.WGS84_CRS:
        assigned_gdf = assigned_gdf.to_crs(config.WGS84_CRS)

    rows = []
    for _, row in assigned_gdf.iterrows():
        source_id = row.get(SOURCE_ID_COLUMN)
        rows.append(
            {
                "tile_project": config.TILE_PROJECT,
                "source_tile_id": source_id if pd.notna(source_id) else None,
                # from_shape sets the SRID explicitly.
                "geometry": from_shape(row.geometry, srid=config.WGS84_SRID),
                "municipality_id": row["municipality_id"],
                "is_built_up": False,
            }
        )
    return rows


def _build_upsert_stmt(rows: list[dict]):
    """Separate from upsert() so tests can check it without a database."""
    stmt = pg_insert(tile_index).values(rows)
    return stmt.on_conflict_do_update(
        index_elements=["tile_project", "source_tile_id"],
        set_={
            "geometry": stmt.excluded.geometry,
            "municipality_id": stmt.excluded.municipality_id,
            # is_built_up is deliberately not updated: this loader only sets
            # an initial False, and a re-run must not overwrite a value that
            # another step has since computed.
        },
    )


def upsert(engine: Engine, rows: list[dict]) -> None:
    """Atomic INSERT ... ON CONFLICT on (tile_project, source_tile_id).

    Rows with a NULL source_tile_id never conflict, so re-running inserts them
    again; main() warns when that applies.
    """
    if not rows:
        return
    with engine.begin() as conn:
        conn.execute(_build_upsert_stmt(rows))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        nargs="+",
        default=[config.RAW_DATA_DIR / "scoop_2023_tile_index_z17.geojson"],
        help=(
            "one or more tile index files (one per UTM zone); all must "
            "share the same CRS"
        ),
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print rows without writing to the DB"
    )
    args = parser.parse_args()

    frames = []
    for path in args.input:
        if not path.exists():
            print(f"Skipping missing input: {path}")
            continue
        frames.append(gpd.read_file(path))
    if not frames:
        raise RuntimeError(f"No input files found among: {args.input}")
    # pd.concat stacks coordinates without reprojecting or checking the CRS.
    crs_values = {str(f.crs) for f in frames}
    if len(crs_values) > 1:
        raise ValueError(
            f"Input files have mismatched CRS: {crs_values} — cannot safely concat."
        )
    tiles_gdf = gpd.GeoDataFrame(
        pd.concat(frames, ignore_index=True), crs=frames[0].crs
    )

    engine = get_engine()
    municipalities_gdf = load_target_municipalities_gdf(engine)
    assigned = assign_municipality(tiles_gdf, municipalities_gdf)

    if SOURCE_ID_COLUMN in assigned.columns:
        missing_source_id = int(assigned[SOURCE_ID_COLUMN].isna().sum())
        if missing_source_id:
            print(
                f"Warning: {missing_source_id} tile(s) have no {SOURCE_ID_COLUMN} — "
                "won't get idempotent-upsert protection on re-run."
            )

    rows = build_rows(assigned)
    dropped = len(tiles_gdf) - len(rows)
    print(
        f"Built {len(rows)} tile row(s) from {len(tiles_gdf)} source feature(s) "
        f"({dropped} dropped as outside all target municipalities)."
    )

    if args.dry_run:
        return

    upsert(engine, rows)
    print("Done.")


if __name__ == "__main__":
    main()
