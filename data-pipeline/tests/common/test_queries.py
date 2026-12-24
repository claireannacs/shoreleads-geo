"""queries.load_target_municipalities_gdf: every target must be present.

Needs a live, migrated Postgres. Each test seeds its own prefixed rows and
removes them afterwards, so existing data is not touched.
"""

from __future__ import annotations

import pytest
from geoalchemy2.shape import from_shape
from shapely.geometry import MultiPolygon, Polygon
from sqlalchemy import delete, update

from src.common import config
from src.common.db import get_engine
from src.common.queries import load_target_municipalities_gdf
from src.common.tables import municipalities

pytestmark = pytest.mark.integration

_TEST_PREFIX = "TestTargetMuni_queries_pytest_"


def _box_multipolygon(offset: float) -> MultiPolygon:
    return MultiPolygon(
        [Polygon([(offset, 0), (offset + 1, 0), (offset + 1, 1), (offset, 1)])]
    )


def _delete_municipality(name: str):
    return delete(municipalities).where(municipalities.c.name == name)


@pytest.fixture
def seeded_target_names(monkeypatch):
    """Seeds exactly config.TARGET_MUNICIPALITY_NAMES as throwaway,
    name-prefixed rows, and monkeypatches config.TARGET_MUNICIPALITY_NAMES
    to match — so this never depends on (or risks corrupting) real
    municipality data in whatever DB it runs against.
    """
    test_names = [f"{_TEST_PREFIX}{name}" for name in config.TARGET_MUNICIPALITY_NAMES]
    monkeypatch.setattr(config, "TARGET_MUNICIPALITY_NAMES", test_names)

    engine = get_engine()
    with engine.begin() as conn:
        for i, name in enumerate(test_names):
            conn.execute(
                municipalities.insert().values(
                    name=name,
                    geometry=from_shape(_box_multipolygon(i * 10), srid=4326),
                    is_active=True,
                    has_water_extent=(i == 0),
                )
            )
    try:
        yield test_names
    finally:
        with engine.begin() as conn:
            for name in test_names:
                conn.execute(_delete_municipality(name))


def test_returns_all_target_municipalities_with_expected_columns(
    seeded_target_names,
) -> None:
    gdf = load_target_municipalities_gdf(get_engine())
    assert set(gdf["name"]) == set(seeded_target_names)
    assert list(gdf.columns) == [
        "municipality_id",
        "name",
        "has_water_extent",
        "geometry",
    ]
    assert gdf.crs.to_epsg() == 4326


def test_has_water_extent_passes_through_correctly(seeded_target_names) -> None:
    """Truthy checks, not `is True`/`is False`: a value round-tripped
    through .iterrows() (a mixed-dtype Series per row — int, str, bool,
    geometry) frequently comes back as numpy.bool_, and
    `numpy.bool_(True) is True` is False — a false-negative risk unrelated
    to whether the code under test is actually correct.
    """
    gdf = load_target_municipalities_gdf(get_engine())
    by_name = {row["name"]: row["has_water_extent"] for _, row in gdf.iterrows()}
    first_name = seeded_target_names[0]
    other_names = seeded_target_names[1:]
    assert by_name[first_name]
    assert not any(by_name[n] for n in other_names)


def test_raises_when_no_target_municipalities_found(monkeypatch) -> None:
    monkeypatch.setattr(
        config, "TARGET_MUNICIPALITY_NAMES", [f"{_TEST_PREFIX}NoneExist"]
    )
    with pytest.raises(RuntimeError, match="Expected all"):
        load_target_municipalities_gdf(get_engine())


def test_raises_when_a_target_municipality_row_is_missing(seeded_target_names) -> None:
    """The completeness gap this function specifically closes: not just
    zero rows, but a partial set too. Delete one of the three seeded rows
    and confirm the remaining two aren't silently accepted.
    """
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(_delete_municipality(seeded_target_names[0]))
    with pytest.raises(RuntimeError, match="Missing"):
        load_target_municipalities_gdf(engine)


def test_raises_when_a_target_municipality_row_has_is_active_false(
    seeded_target_names,
) -> None:
    """A row that still exists but no longer has is_active=True must be
    treated the same as a missing row. This locks in that the query's
    two-clause WHERE (name AND is_active) collapsing these two cases
    together is deliberate, tested behavior, not an untested side effect
    of adding the name filter.
    """
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            update(municipalities)
            .where(municipalities.c.name == seeded_target_names[0])
            .values(is_active=False)
        )
    with pytest.raises(RuntimeError, match="Missing"):
        load_target_municipalities_gdf(engine)
