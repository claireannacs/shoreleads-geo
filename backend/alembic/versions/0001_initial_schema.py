"""initial schema

Hand-written: Alembic autogenerate mishandles PostGIS geometry columns and GIST
indexes. Must match app/db/models.py; review both together.

Revision ID: 0001
Revises:
"""

from __future__ import annotations

import geoalchemy2
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# create_type=False: the type is created and dropped explicitly below. Without
# it, SQLAlchemy's own table hooks would try to create the type a second time.
tile_order_status = postgresql.ENUM(
    "not_ordered",
    "ordered",
    "received",
    "processing",
    "failed",
    "stale",
    name="tile_order_status",
    create_type=False,
)


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            name,
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        )
        for name in ("created_at", "updated_at")
    ]


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    tile_order_status.create(op.get_bind(), checkfirst=True)

    # spatial_index=False: GeoAlchemy2 would otherwise add its own GIST index
    # alongside the explicitly named ones below.
    op.create_table(
        "municipalities",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "geometry",
            geoalchemy2.Geometry("MULTIPOLYGON", srid=4326, spatial_index=False),
            nullable=False,
        ),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "has_water_extent", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        *_timestamps(),
        sa.UniqueConstraint("name", name="uq_municipalities_name"),
    )
    op.create_index(
        "ix_municipalities_geometry",
        "municipalities",
        ["geometry"],
        postgresql_using="gist",
    )

    op.create_table(
        "tile_index",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tile_project", sa.String(), nullable=False),
        sa.Column("source_tile_id", sa.String(), nullable=True),
        sa.Column(
            "geometry",
            geoalchemy2.Geometry("POLYGON", srid=4326, spatial_index=False),
            nullable=False,
        ),
        sa.Column(
            "municipality_id",
            sa.Integer(),
            sa.ForeignKey("municipalities.id"),
            nullable=False,
        ),
        sa.Column(
            "order_status",
            tile_order_status,
            nullable=False,
            server_default="not_ordered",
        ),
        sa.Column(
            "is_built_up", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("capture_date", sa.Date(), nullable=True),
        sa.Column("source_crs", sa.String(), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint(
            "tile_project", "source_tile_id", name="uq_tile_index_project_source_id"
        ),
    )
    op.create_index(
        "ix_tile_index_geometry", "tile_index", ["geometry"], postgresql_using="gist"
    )
    op.create_index("ix_tile_index_municipality_id", "tile_index", ["municipality_id"])
    op.create_index("ix_tile_index_order_status", "tile_index", ["order_status"])
    op.create_index("ix_tile_index_is_built_up", "tile_index", ["is_built_up"])


def downgrade() -> None:
    op.drop_table("tile_index")
    op.drop_table("municipalities")
    tile_order_status.drop(op.get_bind(), checkfirst=True)
    # The postgis extension is left in place: other schemas may depend on it.
