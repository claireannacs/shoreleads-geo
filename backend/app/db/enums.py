from __future__ import annotations

import enum


class OrderStatus(str, enum.Enum):
    """tile_index.order_status: per-tile imagery state."""

    NOT_ORDERED = "not_ordered"
    ORDERED = "ordered"
    RECEIVED = "received"
    PROCESSING = "processing"
    FAILED = "failed"
    STALE = "stale"  # newer imagery is available for this tile
