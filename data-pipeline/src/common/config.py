"""Central config: environment loading and shared constants.

An already-set shell variable always wins; `load_dotenv()` only fills in what
is missing. This matches `backend/alembic/env.py`, so `DATABASE_URL` resolves
the same way from a terminal, an IDE or CI.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_WORKSPACE_ROOT / ".env")

# --- Connection / storage -------------------------------------------------

DATABASE_URL: str | None = os.environ.get("DATABASE_URL")

R2_ACCESS_KEY_ID: str | None = os.environ.get("R2_ACCESS_KEY_ID")
R2_SECRET_ACCESS_KEY: str | None = os.environ.get("R2_SECRET_ACCESS_KEY")
R2_BUCKET: str | None = os.environ.get("R2_BUCKET")
R2_ENDPOINT_URL: str | None = os.environ.get("R2_ENDPOINT_URL")

# --- Paths -----------------------------------------------------------------

RAW_DATA_DIR = _WORKSPACE_ROOT / "data" / "raw"

# --- Example scope ---------------------------------------------------------

# Example municipalities; replace with any names from the source layer.
TARGET_MUNICIPALITY_NAMES: list[str] = [
    "Burlington",
    "Oakville",
    "Niagara-on-the-Lake",
]
TILE_PROJECT = "SCOOP-2023"

# --- Geometry --------------------------------------------------------------

# Everything is stored in WGS84. The UTM zone for area/distance math is resolved
# per geometry (see common/geo.py): Ontario spans several zones, so a single
# hardcoded one would silently misproject anything past its boundary.
WGS84_CRS = "EPSG:4326"
WGS84_SRID = 4326

# A tile straddling two municipalities goes to the one it overlaps most, by
# area. If the winner's share is below 0.5 + this/2, log a warning: a near-even
# split makes that choice fairly arbitrary.
TILE_MUNICIPALITY_NEAR_TIE_MARGIN = 0.10
