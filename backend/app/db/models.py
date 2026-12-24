from __future__ import annotations

from datetime import date
from typing import Any

from geoalchemy2 import Geometry
from sqlalchemy import (
    Boolean,
    Date,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin
from app.db.enums import OrderStatus


class Municipality(Base, TimestampMixin):
    __tablename__ = "municipalities"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Unique so load_municipalities.py can upsert atomically (ON CONFLICT)
    # instead of a SELECT-then-branch with a TOCTOU gap between runs.
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    # Built from the source layer's Mainland + Islands polygons only. A
    # municipal water boundary can extend across a shared lake without
    # tracking who holds the adjacent shore, so including Water could assign
    # a location to the wrong municipality. Islands have an unambiguous owner.
    geometry: Mapped[Any] = mapped_column(
        Geometry("MULTIPOLYGON", srid=4326, spatial_index=False), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # True if the source layer has any Water row for this municipality.
    # Informational only; not reflected in `geometry`.
    has_water_extent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    tiles: Mapped[list[TileIndex]] = relationship(back_populates="municipality")

    __table_args__ = (
        Index("ix_municipalities_geometry", "geometry", postgresql_using="gist"),
    )


class TileIndex(Base, TimestampMixin):
    __tablename__ = "tile_index"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Free text, not an enum: a versioned release label (e.g. "SCOOP-2023").
    # New releases should not need a migration.
    tile_project: Mapped[str] = mapped_column(String, nullable=False)
    # The source index's own per-tile name. Nullable because the source allows
    # blanks. Postgres never treats two NULLs as equal, so unnamed tiles don't
    # collide under the unique constraint below; they just aren't deduplicated.
    source_tile_id: Mapped[str | None] = mapped_column(String, nullable=True)
    geometry: Mapped[Any] = mapped_column(
        Geometry("POLYGON", srid=4326, spatial_index=False), nullable=False
    )
    municipality_id: Mapped[int] = mapped_column(
        ForeignKey("municipalities.id"), nullable=False
    )
    order_status: Mapped[OrderStatus] = mapped_column(
        SqlEnum(
            OrderStatus,
            name="tile_order_status",
            values_callable=lambda e: [member.value for member in e],
        ),
        nullable=False,
        default=OrderStatus.NOT_ORDERED,
    )
    is_built_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Per-tile capture date; tile_project is a coarser label covering many tiles.
    capture_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Read from the raster's own header, never assumed. NULL until the tile's
    # imagery has been read (see data-pipeline/src/common/geo.py).
    source_crs: Mapped[str | None] = mapped_column(String, nullable=True)

    municipality: Mapped[Municipality] = relationship(back_populates="tiles")

    __table_args__ = (
        Index("ix_tile_index_geometry", "geometry", postgresql_using="gist"),
        Index("ix_tile_index_municipality_id", "municipality_id"),
        Index("ix_tile_index_order_status", "order_status"),
        Index("ix_tile_index_is_built_up", "is_built_up"),
        UniqueConstraint(
            "tile_project", "source_tile_id", name="uq_tile_index_project_source_id"
        ),
    )
