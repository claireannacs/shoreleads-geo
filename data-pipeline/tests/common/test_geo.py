"""geo.py: CRS resolution (ground-truth-first, UTM-derived fallback,
boundary-straddle check) and the centroid-vs-representative_point anchor
choice. Uses small, programmatically-built geometries rather than checked-in
fixtures — this is pure geometric/CRS logic.
"""

from __future__ import annotations

from unittest.mock import patch

import geopandas as gpd
import pyproj
import pytest
from shapely.geometry import Point, Polygon

from src.common import geo

# Burlington, Ontario — well inside UTM zone 17N (zones are 6° wide; 17N spans
# -84°W to -78°W). WGS84/UTM 17N is EPSG:32617; NAD83/UTM 17N (the more
# likely real-world CRS for Ontario orthophotography) is EPSG:26917 — both
# are exercised below so a WGS84-specific assumption can't hide.
BURLINGTON_LON, BURLINGTON_LAT = -79.8000, 43.3300
UTM_17N_EPSGS = [32617, 26917]  # WGS84 / UTM 17N, NAD83 / UTM 17N


def _gdf(*geoms) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(geometry=list(geoms), crs="EPSG:4326")


# --- is_utm_crs -----------------------------------------------------------


@pytest.mark.parametrize("epsg", UTM_17N_EPSGS)
def test_is_utm_crs_true_for_utm_projection(epsg: int) -> None:
    assert geo.is_utm_crs(pyproj.CRS.from_epsg(epsg))


def test_is_utm_crs_false_for_geographic_crs() -> None:
    assert not geo.is_utm_crs(pyproj.CRS.from_epsg(4326))  # WGS84, lon/lat


# --- sanity_check_utm_extent (bbox-based) -----------------------------------


@pytest.mark.parametrize("epsg", UTM_17N_EPSGS)
def test_sanity_check_utm_extent_passes_for_bbox_inside_area_of_use(epsg: int) -> None:
    crs = pyproj.CRS.from_epsg(epsg)
    area = crs.area_of_use
    mid_lon = (area.west + area.east) / 2
    mid_lat = (area.south + area.north) / 2
    # A tiny bbox around the zone's own center — must not raise.
    geo.sanity_check_utm_extent(
        crs, mid_lon - 0.01, mid_lat - 0.01, mid_lon + 0.01, mid_lat + 0.01
    )


def test_sanity_check_utm_extent_raises_for_bbox_far_outside_area_of_use() -> None:
    crs = pyproj.CRS.from_epsg(32617)  # UTM 17N — a northern-hemisphere zone
    with pytest.raises(geo.CrsResolutionError):
        # Far southern hemisphere: unambiguously outside, regardless of the
        # exact bounds pyproj reports.
        geo.sanity_check_utm_extent(crs, -79.7, -60.1, -79.6, -60.0)


def test_sanity_check_utm_extent_raises_for_realistic_boundary_mislabel() -> None:
    """The scenario this whole design is actually protecting against: a
    tile-sized bbox solidly inside UTM 18N territory (~-77.5°W), mislabeled
    with a UTM 17N source_crs. Not a "wildly wrong" case (e.g. Europe) —
    the kind of off-by-one-zone mislabel a real tile near the 17N/18N
    boundary could plausibly produce.
    """
    crs = pyproj.CRS.from_epsg(32617)  # claims UTM 17N
    with pytest.raises(geo.CrsResolutionError):
        geo.sanity_check_utm_extent(crs, -77.55, 44.0, -77.45, 44.1)


def test_sanity_check_utm_extent_raises_for_just_outside_the_zone_edge() -> None:
    """A same-hemisphere, same-latitude-band point just past the western
    edge of UTM 17N's area of use — exercises the actual boundary
    comparison, not just an extreme/unambiguous case.
    """
    crs = pyproj.CRS.from_epsg(32617)
    area = crs.area_of_use
    just_outside = area.west - 0.5
    with pytest.raises(geo.CrsResolutionError):
        geo.sanity_check_utm_extent(
            crs,
            just_outside - 0.01,
            BURLINGTON_LAT,
            just_outside + 0.01,
            BURLINGTON_LAT + 0.01,
        )


# --- utm_crs_for_point ------------------------------------------------------
# (always derives WGS84-datum UTM by design — datum_name="WGS 84" is
# hardcoded in geo.py for the derive-from-scratch path, so a 26917 case
# here would test the wrong thing; the NAD83 case belongs on
# resolve_metric_crs's trust-the-header path below instead, where a real
# tile_index.source_crs would actually carry that datum.)


def test_utm_crs_for_point_resolves_burlington_to_zone_17n() -> None:
    crs = geo.utm_crs_for_point(BURLINGTON_LON, BURLINGTON_LAT)
    assert crs.to_epsg() == 32617


def test_utm_crs_for_point_raises_for_no_match(monkeypatch) -> None:
    monkeypatch.setattr(geo.pyproj.database, "query_utm_crs_info", lambda **_: [])
    with pytest.raises(geo.CrsResolutionError):
        geo.utm_crs_for_point(0.0, 0.0)


# --- _anchor_point: centroid vs representative_point ------------------------

_NOTCHED = Polygon(
    [(0, 0), (10, 0), (10, 10), (6, 10), (6, 4), (4, 4), (4, 10), (0, 10)]
)


def test_anchor_point_centroid_can_fall_outside_concave_geometry() -> None:
    """Shapely computes both facts here; nothing is hand-asserted about
    where the centroid "should" be.
    """
    assert not _NOTCHED.centroid.within(_NOTCHED)
    assert _NOTCHED.representative_point().within(_NOTCHED)


def test_anchor_point_uses_centroid_by_default() -> None:
    square = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    assert geo._anchor_point(square, representative_point=False).equals(square.centroid)


def test_anchor_point_uses_representative_point_when_requested() -> None:
    anchor = geo._anchor_point(_NOTCHED, representative_point=True)
    assert anchor.within(_NOTCHED)


# --- resolve_metric_crs / to_utm / buffer_m ---------------------------------


@pytest.mark.parametrize("epsg", UTM_17N_EPSGS)
def test_resolve_metric_crs_uses_source_crs_directly_when_utm(epsg: int) -> None:
    """The NAD83 (26917) case here is the one that matters most: it's the
    more likely real-world source_crs for actual Ontario orthophotography,
    and resolve_metric_crs is the actual
    integration point a real tile_index.source_crs value flows through —
    is_utm_crs/sanity_check_utm_extent being datum-agnostic doesn't by
    itself prove resolve_metric_crs's branching logic is too.
    """
    tile = _gdf(Point(BURLINGTON_LON, BURLINGTON_LAT).buffer(0.001))
    resolved = geo.resolve_metric_crs(tile, source_crs=f"EPSG:{epsg}")
    assert resolved.to_epsg() == epsg


def test_resolve_metric_crs_trusts_header_without_deriving() -> None:
    """Proves the trust-vs-derive branches actually differ in *behavior*,
    not just final output — a refactor that always re-derives regardless
    of source_crs would silently drop the "trust the header" design intent
    while still passing the parametrized test above, since Burlington derives
    to 32617 anyway (though not to 26917, which is exactly why NAD83 is
    included there and not here — this spy check only needs one case).
    """
    tile = _gdf(Point(BURLINGTON_LON, BURLINGTON_LAT).buffer(0.001))
    with patch.object(geo, "utm_crs_for_point", wraps=geo.utm_crs_for_point) as spy:
        geo.resolve_metric_crs(tile, source_crs="EPSG:32617")
    spy.assert_not_called()


def test_resolve_metric_crs_falls_through_and_derives_when_source_crs_not_utm() -> None:
    """A geographic source_crs (e.g. tile_index.source_crs read as plain
    lon/lat) must not be treated as already-metric — falls through to
    zone-from-anchor-point derivation, and this time utm_crs_for_point
    *is* actually called (not just coincidentally equal output).
    """
    tile = _gdf(Point(BURLINGTON_LON, BURLINGTON_LAT).buffer(0.001))
    with patch.object(geo, "utm_crs_for_point", wraps=geo.utm_crs_for_point) as spy:
        resolved = geo.resolve_metric_crs(tile, source_crs="EPSG:4326")
    spy.assert_called()
    assert resolved.to_epsg() == 32617


def test_resolve_metric_crs_derives_zone_without_source_crs() -> None:
    tile = _gdf(Point(BURLINGTON_LON, BURLINGTON_LAT).buffer(0.001))
    resolved = geo.resolve_metric_crs(tile)
    assert resolved.to_epsg() == 32617


def test_resolve_metric_crs_raises_on_boundary_straddle_derived() -> None:
    """No source_crs given — derive-from-scratch path. A geometry spanning
    the 17N/18N boundary (-78°W) must not be silently reprojected to
    either zone. Large/synthetic on purpose, to isolate the zone-agreement
    logic from any bbox-precision concern (covered separately below with
    a realistically tile-sized sliver).
    """
    straddling = _gdf(Polygon([(-79, 44), (-77, 44), (-77, 45), (-79, 45)]))
    with pytest.raises(geo.CrsResolutionError):
        geo.resolve_metric_crs(straddling)


def test_resolve_metric_crs_raises_on_realistic_tile_sized_straddle() -> None:
    """A tile-sized sliver (~0.02° ≈ 2km wide) straddling exactly -78°W —
    where floating-point/rounding behavior at the real boundary would
    actually surface, unlike the 2°-wide synthetic case above.
    """
    sliver = _gdf(
        Polygon([(-78.01, 44.0), (-77.99, 44.0), (-77.99, 44.01), (-78.01, 44.01)])
    )
    with pytest.raises(geo.CrsResolutionError):
        geo.resolve_metric_crs(sliver)


def test_resolve_metric_crs_source_crs_sanity_check_raises_on_mismatch() -> None:
    """A source_crs claiming UTM 17N whose geometry doesn't actually fall
    inside that zone's area of use is a mislabeled/malformed file — must
    raise, not silently trust the header. (The realistic near-boundary
    version of this is covered directly on sanity_check_utm_extent above;
    this is the resolve_metric_crs integration point for the same check.)
    """
    far_away = _gdf(Point(30.0, 50.0).buffer(0.001))  # nowhere near UTM 17N
    with pytest.raises(geo.CrsResolutionError):
        geo.resolve_metric_crs(far_away, source_crs="EPSG:32617")


def test_to_utm_returns_projected_gdf() -> None:
    tile = _gdf(Point(BURLINGTON_LON, BURLINGTON_LAT).buffer(0.001))
    utm = geo.to_utm(tile)
    assert utm.crs.to_epsg() == 32617


def test_buffer_m_produces_approximately_correct_radius() -> None:
    """area > 0 alone wouldn't catch a units bug (e.g. degrees passed where
    meters expected, off by ~100x) — measure the buffered geometry's actual
    size in UTM meters and check it against the requested radius.
    """
    tile = _gdf(Point(BURLINGTON_LON, BURLINGTON_LAT))
    buffered_wgs84 = geo.buffer_m(tile, 100.0)
    assert buffered_wgs84.crs.to_epsg() == 4326

    buffered_utm = geo.to_utm(buffered_wgs84)
    minx, miny, maxx, maxy = buffered_utm.geometry.iloc[0].bounds
    diameter_m = ((maxx - minx) + (maxy - miny)) / 2  # avg of width/height
    assert 195 <= diameter_m <= 205  # ~200m diameter for a 100m-radius buffer
