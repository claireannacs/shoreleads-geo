"""Shared database queries that return GeoDataFrames."""

from __future__ import annotations

import geopandas as gpd
from geoalchemy2.shape import to_shape
from sqlalchemy import Engine, select

from src.common import config
from src.common.tables import municipalities


def load_target_municipalities_gdf(engine: Engine) -> gpd.GeoDataFrame:
    """Target municipality polygons from the database.

    Depends on load_municipalities.py having run. Raises unless every name in
    config.TARGET_MUNICIPALITY_NAMES is present and active, so callers can't
    unknowingly run against incomplete coverage.
    """
    expected = set(config.TARGET_MUNICIPALITY_NAMES)
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                municipalities.c.id,
                municipalities.c.name,
                municipalities.c.geometry,
                municipalities.c.has_water_extent,
            ).where(
                municipalities.c.name.in_(expected),
                municipalities.c.is_active.is_(True),
            )
        ).fetchall()

    # Filtering by name means `found` is always a subset of `expected`, so
    # missing names are the only failure left to check.
    found = {r.name for r in rows}
    missing = expected - found
    if missing:
        raise RuntimeError(
            f"Expected all {len(expected)} target municipalities "
            f"{sorted(expected)}, found {sorted(found)}. Missing: "
            f"{sorted(missing)}. Re-run load_municipalities.py or check "
            "for a partial prior run."
        )

    return gpd.GeoDataFrame(
        [
            {
                "municipality_id": r.id,
                "name": r.name,
                "has_water_extent": r.has_water_extent,
            }
            for r in rows
        ],
        geometry=[to_shape(r.geometry) for r in rows],
        crs=config.WGS84_CRS,
    )
