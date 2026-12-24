"""Shared geometry/CRS helpers.

Design: never assume or hardcode a source projection. The real CRS is read from
each raster's own header (rasterio.open(path).crs) and stored in
tile_index.source_crs. This module resolves the metric CRS for any
buffer/area/distance operation from that value when available. Otherwise it
derives the UTM zone from the geometry (e.g. before a tile's imagery has been
read, or if the source CRS is geographic rather than projected).

Call these per municipality or per tile, never on a dataset pooled across
municipalities that might straddle a UTM zone boundary. The check below refuses
to reproject such a case silently.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pyproj
from pyproj.aoi import AreaOfInterest
from shapely.geometry.base import BaseGeometry

from src.common import config


class CrsResolutionError(ValueError):
    """A geometry's metric CRS can't be confidently resolved automatically."""


def read_raster_crs(path: str | Path) -> str:
    """Ground truth: read a raster's native CRS from its own file header.

    Raises if the file has no CRS in its header; never assumes one.
    """
    import rasterio  # local import: only ingestion needs this, not every script

    with rasterio.open(path) as src:
        if src.crs is None:
            raise CrsResolutionError(f"{path} has no CRS in its header.")
        epsg = src.crs.to_epsg()
        if epsg is None:
            raise CrsResolutionError(
                f"{path}'s CRS ({src.crs}) has no EPSG code — needs manual review."
            )
        return f"EPSG:{epsg}"


def is_utm_crs(crs: pyproj.CRS) -> bool:
    """Best-effort check for whether `crs` is itself a UTM projection.

    When true, use it directly instead of re-deriving a zone from
    an anchor point.
    """
    if not crs.is_projected:
        return False
    op = crs.coordinate_operation
    return op is not None and "UTM zone" in (op.name or "")


def sanity_check_utm_extent(
    crs: pyproj.CRS, minx: float, miny: float, maxx: float, maxy: float
) -> None:
    """Raise if any corner of the geometry's bbox falls outside `crs`'s
    defined area of use.

    Checks all four corners, not just an anchor point.
    """
    area = crs.area_of_use
    if area is None:
        return  # nothing to check against; don't block on missing metadata
    for lon, lat in ((minx, miny), (minx, maxy), (maxx, miny), (maxx, maxy)):
        if not (area.west <= lon <= area.east and area.south <= lat <= area.north):
            raise CrsResolutionError(
                f"{crs.to_authority()} claims area of use "
                f"({area.west:.2f},{area.south:.2f})-"
                f"({area.east:.2f},{area.north:.2f}), "
                f"but this geometry's bbox reaches ({lon:.4f},{lat:.4f}) — "
                "mislabeled/malformed source CRS, or the geometry genuinely "
                "straddles a zone boundary. Needs manual review either way."
            )


def utm_crs_for_point(lon: float, lat: float) -> pyproj.CRS:
    """Derive the UTM CRS covering a WGS84 (lon, lat) point via pyproj's own
    UTM lookup rather than a hand-rolled floor((lon+180)/6)+1 formula.
    """
    matches = pyproj.database.query_utm_crs_info(
        datum_name="WGS 84",
        area_of_interest=AreaOfInterest(
            west_lon_degree=lon,
            south_lat_degree=lat,
            east_lon_degree=lon,
            north_lat_degree=lat,
        ),
    )
    if not matches:
        raise CrsResolutionError(f"No UTM zone found covering ({lon}, {lat}).")
    return pyproj.CRS.from_authority(matches[0].auth_name, matches[0].code)


def _anchor_point(geom: BaseGeometry, representative_point: bool) -> BaseGeometry:
    """Pick the point used to probe a geometry's UTM zone.

    `.centroid` is a fast geometric-mean calculation with no guarantee it
    falls inside the geometry which is fine for tiles (small, roughly rectangular,
    default). For anything irregular/concave (e.g., a municipality boundary with
    concave coastline, inlets, islands) a centroid can land outside the
    polygon entirely (e.g. in a bay), so those callers should pass
    `representative_point=True` to get Shapely's `.representative_point()`,
    which costs more but is guaranteed to land inside the geometry.
    """
    return geom.representative_point() if representative_point else geom.centroid


def resolve_metric_crs(
    gdf: gpd.GeoDataFrame,
    source_crs: str | None = None,
    representative_point: bool = False,
) -> pyproj.CRS:
    """Resolve the CRS to use for metric ops on `gdf`, per the design:

    1. If `source_crs` is given (from tile_index.source_crs, i.e. read from
       an actual pulled raster's header) and is already UTM, use it directly
       after sanity-checking its area of use (step 3).
    2. Otherwise, derive the UTM zone from an anchor point (step 4), with a
       boundary-straddle check (step 5): the zone from the anchor point must
       agree with the zones computed independently from the bbox's min/max
       longitude, or this raises an error.

    Pass `representative_point=True` for irregular shapes (municipality
    boundaries) where a centroid isn't guaranteed to land inside the
    geometry. Leave it False for tiles.
    """
    wgs84 = (
        gdf
        if gdf.crs is None or str(gdf.crs) == config.WGS84_CRS
        else gdf.to_crs(config.WGS84_CRS)
    )
    minx, miny, maxx, maxy = wgs84.total_bounds
    anchor = _anchor_point(wgs84.geometry.union_all(), representative_point)

    if source_crs:
        crs = pyproj.CRS.from_user_input(source_crs)
        if is_utm_crs(crs):
            sanity_check_utm_extent(crs, minx, miny, maxx, maxy)
            return crs
        # not UTM (e.g. geographic lon/lat) -> fall through to step 4

    mid_lat = (miny + maxy) / 2
    zone_anchor = utm_crs_for_point(anchor.x, anchor.y)
    zone_west = utm_crs_for_point(minx, mid_lat)
    zone_east = utm_crs_for_point(maxx, mid_lat)
    if zone_west.to_epsg() != zone_east.to_epsg():
        raise CrsResolutionError(
            f"Geometry spans UTM zones {zone_west.to_authority()} to "
            f"{zone_east.to_authority()} (longitude {minx:.4f} to "
            f"{maxx:.4f}) — reproject per-municipality or per-tile instead "
            "of on the pooled dataset."
        )
    return zone_anchor


def to_utm(
    gdf: gpd.GeoDataFrame,
    source_crs: str | None = None,
    representative_point: bool = False,
) -> gpd.GeoDataFrame:
    """Reproject to the resolved metric CRS for this GeoDataFrame."""
    crs = resolve_metric_crs(
        gdf, source_crs=source_crs, representative_point=representative_point
    )
    return gdf.to_crs(crs)


def to_wgs84(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Reproject back to WGS84 (EPSG:4326) before writing to Postgres."""
    return gdf.to_crs(config.WGS84_CRS)


def buffer_m(
    gdf: gpd.GeoDataFrame,
    distance_m: float,
    source_crs: str | None = None,
    representative_point: bool = False,
) -> gpd.GeoDataFrame:
    """Buffer geometries by `distance_m` meters, returned back in WGS84."""
    utm = to_utm(gdf, source_crs=source_crs, representative_point=representative_point)
    utm = utm.set_geometry(utm.geometry.buffer(distance_m))
    return to_wgs84(utm)
