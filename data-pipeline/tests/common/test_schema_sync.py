"""Schema-drift safeguard: keeps common/tables.py in sync with the backend's
migrations without importing backend code.

Requires a live, Alembic-migrated Postgres: `docker compose up -d postgres`
+ `cd backend && alembic upgrade head`, then `pytest -m integration`.
"""

from __future__ import annotations

import pytest
from geoalchemy2 import Geometry
from sqlalchemy import inspect, text

from src.common import tables
from src.common.db import get_engine
from src.common.tables import metadata

pytestmark = pytest.mark.integration


def test_core_table_columns_are_subset_of_live_schema() -> None:
    """Iterates `metadata.tables` directly, not a hand-maintained list — any
    table added to common/tables.py is
    automatically covered here, no separate list to keep in sync. (Every
    table on this metadata object is assumed to mirror a backend-owned
    table — see the contract note in common/tables.py's docstring.)
    """
    inspector = inspect(get_engine())
    for table in metadata.tables.values():
        live_columns = {col["name"] for col in inspector.get_columns(table.name)}
        declared_columns = set(table.columns.keys())
        missing = declared_columns - live_columns
        assert not missing, (
            f"common/tables.py declares columns on '{table.name}' that "
            f"don't exist in the live schema: {missing}. Either the live DB "
            "needs a migration, or common/tables.py has drifted."
        )


def test_geometry_column_srids_match_live_schema() -> None:
    """Column existence alone doesn't catch an SRID drift (e.g. a geometry
    column silently reprojected). Scoped narrowly to SRID specifically —
    not general type-equality checking, which is fragile against reflected
    types (especially PostGIS geometry) and lower-value than this concrete,
    documented risk.
    """
    engine = get_engine()
    with engine.connect() as conn:
        for table in metadata.tables.values():
            for column in table.columns:
                if not isinstance(column.type, Geometry):
                    continue
                # geometry_columns is keyed by (schema, table, column) and not
                # filtering on schema means a project with more than one
                # schema could match more than one row. fetchall() + an
                # explicit ambiguity check, rather than fetchone(), so a same-named
                # column in an unrelated schema can never hide a real
                # mismatch.
                rows = conn.execute(
                    text(
                        "SELECT srid FROM geometry_columns "
                        "WHERE f_table_name = :table_name "
                        "AND f_geometry_column = :column_name"
                    ),
                    {"table_name": table.name, "column_name": column.name},
                ).fetchall()
                assert len(rows) <= 1, (
                    f"{table.name}.{column.name} matched {len(rows)} rows "
                    "in geometry_columns — ambiguous, expected at most one "
                    "(add schema filtering if multiple schemas are now in "
                    "use)."
                )
                assert rows, (
                    f"{table.name}.{column.name} is declared as a Geometry "
                    "column in common/tables.py but isn't registered in "
                    "PostGIS's geometry_columns view on the live DB."
                )
                live_srid = rows[0][0]
                assert live_srid == column.type.srid, (
                    f"SRID drift on {table.name}.{column.name}: "
                    f"common/tables.py declares srid={column.type.srid}, "
                    f"live schema has srid={live_srid}."
                )


def test_tile_order_status_enum_matches_live_postgres_type() -> None:
    """Matches backend/app/db/enums.py's OrderStatus, checked against the
    live Postgres enum type's actual labels via pg_enum.
    """
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT enumlabel FROM pg_enum "
                "JOIN pg_type ON pg_enum.enumtypid = pg_type.oid "
                "WHERE pg_type.typname = :type_name "
                "ORDER BY pg_enum.enumsortorder"
            ),
            {"type_name": "tile_order_status"},
        ).fetchall()
        live_labels = [row[0] for row in rows]
    assert live_labels == list(tables.tile_order_status.enums), (
        f"tile_order_status enum drift: common/tables.py declares "
        f"{tables.tile_order_status.enums}, live Postgres has {live_labels}."
    )
