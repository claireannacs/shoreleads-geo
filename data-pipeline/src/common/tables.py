"""SQLAlchemy Core tables mirroring backend/app/db/models.py.

The two workspaces have separate environments, so this does not import the
backend's ORM models. tests/common/test_schema_sync.py guards against drift by
comparing every table on `metadata` with a live, migrated database. Tables that
the backend does not own should therefore use a different MetaData object.
"""

from __future__ import annotations

from geoalchemy2 import Geometry
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
)
from sqlalchemy.dialects.postgresql import ENUM

metadata = MetaData()

# Matches backend/app/db/enums.py OrderStatus. create_type=False: the backend's
# migration owns this Postgres type.
tile_order_status = ENUM(
    "not_ordered",
    "ordered",
    "received",
    "processing",
    "failed",
    "stale",
    name="tile_order_status",
    create_type=False,
)

municipalities = Table(
    "municipalities",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String, nullable=False, unique=True),
    # Mainland + Islands only; see load_municipalities.py.
    Column("geometry", Geometry("MULTIPOLYGON", srid=4326), nullable=False),
    Column("is_active", Boolean, nullable=False, default=False),
    Column("has_water_extent", Boolean, nullable=False, default=False),
    Column("created_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
)

tile_index = Table(
    "tile_index",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("tile_project", String, nullable=False),
    # Unique together with tile_project.
    Column("source_tile_id", String, nullable=True),
    Column("geometry", Geometry("POLYGON", srid=4326), nullable=False),
    Column(
        "municipality_id",
        Integer,
        ForeignKey("municipalities.id"),
        nullable=False,
    ),
    Column("order_status", tile_order_status, nullable=False),
    Column("is_built_up", Boolean, nullable=False),
    Column("capture_date", Date, nullable=True),
    Column("source_crs", String, nullable=True),
    Column("created_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
)
