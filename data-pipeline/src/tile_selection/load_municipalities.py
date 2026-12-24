"""Load the target municipalities into `municipalities`.

Source: Ontario GeoHub's "Municipal Boundary - Lower and Single Tier" layer,
as GeoJSON.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import geopandas as gpd
from geoalchemy2.shape import from_shape
from shapely.geometry import MultiPolygon
from sqlalchemy import Engine
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.common import config
from src.common.db import get_engine
from src.common.tables import municipalities

# Field names from the source layer.
NAME_COLUMN = "MUNICIPAL_NAME"
EXTENT_TYPE_COLUMN = "MUNICIPAL_AREA_EXTENT_TYPE"

# A municipality can span several source features, split by extent type.
# Water is excluded from `geometry`: a municipal water boundary can extend across
# a shared lake without tracking who holds the adjacent shore. Islands are
# included because they have an unambiguous owner.
GEOMETRY_EXTENT_TYPES = {"Mainland", "Islands"}
WATER_EXTENT_TYPE = "Water"


def filter_targets(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Keep rows of any extent type whose name is a target municipality."""
    return gdf[gdf[NAME_COLUMN].isin(config.TARGET_MUNICIPALITY_NAMES)].copy()


def build_rows(gdf: gpd.GeoDataFrame) -> list[dict]:
    """One row per target municipality present in `gdf`.

    Dissolves Mainland and Islands rows into one geometry per name, and sets
    has_water_extent if a Water row exists. A name with only Water rows yields
    no row; validate_all_targets_found() reports that.
    """
    targets = filter_targets(gdf)
    if targets.empty:
        return []

    water_names = set(
        targets.loc[targets[EXTENT_TYPE_COLUMN] == WATER_EXTENT_TYPE, NAME_COLUMN]
    )

    geometry_source = targets[targets[EXTENT_TYPE_COLUMN].isin(GEOMETRY_EXTENT_TYPES)]
    if geometry_source.empty:
        return []
    dissolved = geometry_source.dissolve(by=NAME_COLUMN, as_index=False)

    # GeoJSON is WGS84 by spec and geopandas assigns that by default, so a
    # missing CRS means something is wrong with the input. Don't guess.
    if dissolved.crs is None:
        raise ValueError(
            f"{NAME_COLUMN} source file has no CRS — refusing to assume "
            "WGS84. Confirm the input is valid GeoJSON."
        )
    if str(dissolved.crs) != config.WGS84_CRS:
        dissolved = dissolved.to_crs(config.WGS84_CRS)

    rows = []
    for _, row in dissolved.iterrows():
        geom = row.geometry
        # municipalities.geometry is MULTIPOLYGON — dissolve() returns a
        # bare Polygon when only one Mainland/Islands row matched a name
        # (no multi-part union needed); normalize so every row is
        # consistently a MultiPolygon before writing.
        if geom.geom_type == "Polygon":
            geom = MultiPolygon([geom])
        name = row[NAME_COLUMN]
        rows.append(
            {
                "name": name,
                # from_shape sets the SRID explicitly; a raw Shapely object
                # could bind with SRID 0 instead of 4326.
                "geometry": from_shape(geom, srid=config.WGS84_SRID),
                "is_active": True,
                "has_water_extent": name in water_names,
            }
        )
    return rows


def validate_all_targets_found(gdf: gpd.GeoDataFrame, rows: list[dict]) -> None:
    """Raise if any target municipality is missing from `rows`.

    A spelling mismatch with the source layer would otherwise drop one
    municipality silently. Distinguishes names absent from the source from
    names present without a usable Mainland or Islands row.
    """
    found = {row["name"] for row in rows}
    missing = set(config.TARGET_MUNICIPALITY_NAMES) - found
    if not missing:
        return
    target_names_in_source = set(filter_targets(gdf)[NAME_COLUMN])
    not_in_source = missing - target_names_in_source
    no_usable_geometry = missing & target_names_in_source
    details = []
    if not_in_source:
        details.append(f"not present in source at all: {not_in_source}")
    if no_usable_geometry:
        details.append(
            f"present in source but had no {GEOMETRY_EXTENT_TYPES} row "
            f"(only {WATER_EXTENT_TYPE}?): {no_usable_geometry}"
        )
    raise RuntimeError(
        f"Expected all target municipalities, missing: {missing}. "
        f"Found: {found}. {'; '.join(details)}. "
        f"Check {NAME_COLUMN} spelling in the source layer."
    )


def _build_upsert_stmt(rows: list[dict]):
    """Separate from upsert() so tests can check the statement without a database.

    Updates is_active on conflict, which assumes this loader owns every row it
    names.
    """
    stmt = pg_insert(municipalities).values(rows)
    return stmt.on_conflict_do_update(
        index_elements=["name"],
        set_={
            "geometry": stmt.excluded.geometry,
            "is_active": stmt.excluded.is_active,
            "has_water_extent": stmt.excluded.has_water_extent,
        },
    )


def upsert(engine: Engine, rows: list[dict]) -> None:
    """Atomic INSERT ... ON CONFLICT on the unique municipality name."""
    if not rows:
        return
    with engine.begin() as conn:
        conn.execute(_build_upsert_stmt(rows))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=config.RAW_DATA_DIR / "municipal_boundary_lower_single_tier.geojson",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print rows without writing to the DB"
    )
    args = parser.parse_args()

    gdf = gpd.read_file(args.input)
    rows = build_rows(gdf)
    # Checked before the dry-run branch so a dry run catches it too.
    validate_all_targets_found(gdf, rows)

    print(f"Built {len(rows)} municipality row(s) from {len(gdf)} source feature(s):")
    for row in rows:
        print(f"  - {row['name']} (has_water_extent={row['has_water_extent']})")

    if args.dry_run:
        return

    upsert(get_engine(), rows)
    print("Done.")


if __name__ == "__main__":
    main()
