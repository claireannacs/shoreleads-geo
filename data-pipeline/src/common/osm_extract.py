"""Local extraction from a regional .osm.pbf file (e.g. from Geofabrik).

Filtering a local file with pyosmium avoids the rate and size limits of the
public Overpass API and is cheap to rerun. The .osm.pbf format keeps all tags;
shapefile extracts drop some.

Tag values are passed through verbatim, including negative assertions such as
`building=no`. Interpreting them is left to the caller.
"""

from __future__ import annotations

import logging
from pathlib import Path

import geopandas as gpd
import osmium
import osmium.geom
from shapely import wkb as shapely_wkb
from shapely.geometry import Polygon

logger = logging.getLogger(__name__)

# What a malformed way can raise: missing node locations or a degenerate ring.
# Kept narrow so programming errors still surface instead of looking like bad data.
_GEOMETRY_ERRORS = (osmium.InvalidLocationError, RuntimeError, ValueError)

_wkb_factory = osmium.geom.WKBFactory()


def _way_polygon(way: osmium.osm.Way) -> Polygon:
    """Build a polygon from a closed way's nodes."""
    line = shapely_wkb.loads(_wkb_factory.create_linestring(way), hex=True)
    polygon = Polygon(line.coords)
    if polygon.area == 0:
        raise ValueError("degenerate ring: zero area")
    return polygon


class _TaggedWayHandler(osmium.SimpleHandler):
    """Collects closed ways carrying `building=*` or `landuse=*` tags.

    Ways only: multipolygon relations (e.g. a building with a courtyard) are
    not assembled. `apply_file()` calls `way()` once per way.
    """

    def __init__(self) -> None:
        super().__init__()
        self.records: list[dict] = []

    def way(self, w: osmium.osm.Way) -> None:
        tags = dict(w.tags)
        building = tags.get("building")
        landuse = tags.get("landuse")
        if building is None and landuse is None:
            return
        if not w.is_closed():
            return  # not a footprint polygon
        try:
            polygon = _way_polygon(w)
        except _GEOMETRY_ERRORS:
            # One malformed way must not abort the whole file.
            logger.warning(
                "osm_extract: failed to build polygon for way %s (tags=%s) — skipped.",
                w.id,
                tags,
            )
            return
        self.records.append(
            {
                "osm_id": w.id,
                "building": building,
                "landuse": landuse,
                "geometry": polygon,
            }
        )


def extract_building_landuse(pbf_path: str | Path) -> gpd.GeoDataFrame:
    """Filter a local .osm.pbf extract down to tagged building/landuse ways.

    `apply_file` is pyosmium's entry point: it parses `pbf_path` and invokes
    `handler.way(...)` for every way found (see `_TaggedWayHandler`), which
    is what actually populates `handler.records` below.

    Returns a GeoDataFrame (EPSG:4326) with columns `osm_id`, `building`
    (nullable), `landuse` (nullable), `geometry`. Reads the whole
    file; the caller clips it to an area of interest.
    """
    handler = _TaggedWayHandler()
    handler.apply_file(str(pbf_path), locations=True)
    return gpd.GeoDataFrame(
        handler.records,
        columns=[
            "osm_id",
            "building",
            "landuse",
            "geometry",
        ],  # keeps the schema when empty
        geometry="geometry",
        crs="EPSG:4326",
    )


class _WaterWayHandler(osmium.SimpleHandler):
    """Collects closed ways tagged `natural=water`.

    Known limitation: ways only. Large lakes, especially those with islands, are
    often mapped as multipolygon relations, which need pyosmium's area API and
    are not assembled here. test_osm_extract.py documents this gap. Compare the
    output with a map before relying on it.
    """

    def __init__(self) -> None:
        super().__init__()
        self.records: list[dict] = []

    def way(self, w: osmium.osm.Way) -> None:
        tags = dict(w.tags)
        if tags.get("natural") != "water":
            return
        if not w.is_closed():
            return  # not a footprint polygon
        try:
            polygon = _way_polygon(w)
        except _GEOMETRY_ERRORS:
            logger.warning(
                "osm_extract: failed to build polygon for water way %s "
                "(tags=%s) — skipped.",
                w.id,
                tags,
            )
            return
        self.records.append(
            {
                "osm_id": w.id,
                "name": tags.get("name"),
                "water": tags.get("water"),  # refinement tag, e.g. "lake"
                "geometry": polygon,
            }
        )


def extract_water_polygons(pbf_path: str | Path) -> gpd.GeoDataFrame:
    """Filter a local .osm.pbf extract down to `natural=water` ways.

    See `_WaterWayHandler` for the ways-only limitation.

    Returns a GeoDataFrame (EPSG:4326) with columns `osm_id`, `name`
    (nullable), `water` (nullable), `geometry`.
    """
    handler = _WaterWayHandler()
    handler.apply_file(str(pbf_path), locations=True)
    return gpd.GeoDataFrame(
        handler.records,
        columns=["osm_id", "name", "water", "geometry"],  # keeps the schema when empty
        geometry="geometry",
        crs="EPSG:4326",
    )
