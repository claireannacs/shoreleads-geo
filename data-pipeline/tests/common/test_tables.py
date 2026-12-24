"""Structural checks on common/tables.py that need no database.

Column correctness is checked against the live schema in test_schema_sync.py.
"""

from __future__ import annotations

from geoalchemy2 import Geometry

from src.common import tables


def test_every_table_has_timestamp_columns() -> None:
    """Matches backend's TimestampMixin (app/db/base.py) — every backend
    table has these, so every Core mirror should too.
    """
    for table in tables.metadata.tables.values():
        assert "created_at" in table.columns, f"{table.name} missing created_at"
        assert "updated_at" in table.columns, f"{table.name} missing updated_at"


def test_every_table_has_an_id_primary_key() -> None:
    for table in tables.metadata.tables.values():
        pk_columns = [c.name for c in table.primary_key.columns]
        assert pk_columns == ["id"], (
            f"{table.name}: expected a single 'id' primary key, got {pk_columns}"
        )


def test_geometry_columns_have_explicit_srid() -> None:
    """An accidental Geometry(...) without srid=4326 defaults to srid=-1 —
    catch that here, cheaply, rather than as the first live-schema test
    failure (test_schema_sync.py's SRID check is the one that verifies
    4326 is *correct*, not just present).
    """
    for table in tables.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, Geometry):
                assert column.type.srid != -1, (
                    f"{table.name}.{column.name} has no explicit srid "
                    "(defaulted to -1); all geometry "
                    "columns are EPSG:4326."
                )


def test_foreign_keys_target_tables_within_this_metadata() -> None:
    """Every FK's target table must itself be declared in tables.py — a
    dangling reference to a table this module doesn't mirror would be a
    real bug (either the FK is wrong, or the target table is missing).
    """
    declared_table_names = set(tables.metadata.tables.keys())
    for table in tables.metadata.tables.values():
        for column in table.columns:
            for fk in column.foreign_keys:
                assert fk.column.table.name in declared_table_names, (
                    f"{table.name}.{column.name} references "
                    f"{fk.column.table.name}, which isn't declared in "
                    "common/tables.py"
                )
