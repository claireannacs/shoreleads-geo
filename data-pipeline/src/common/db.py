"""Shared Postgres engine/connection helper.

Every write-capable script imports `get_engine()`/`get_connection()` from
here rather than constructing its own `create_engine()` call, so connection
pooling and `DATABASE_URL` resolution stay in one place.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, create_engine

from src.common import config

_engine: Engine | None = None


def get_engine() -> Engine:
    """Return a process-wide singleton engine, created on first use.

    Raises if DATABASE_URL isn't set — fail loudly rather than connect to
    nothing."""
    global _engine
    if _engine is None:
        if not config.DATABASE_URL:
            raise RuntimeError(
                "DATABASE_URL is not set. Copy data-pipeline/.env.example to "
                ".env and fill it in, or export it in the shell."
            )
        _engine = create_engine(config.DATABASE_URL, future=True)
    return _engine


@contextmanager
def get_connection() -> Iterator[Connection]:
    """A transactional connection: commits on clean exit, rolls back on error."""
    engine = get_engine()
    with engine.begin() as conn:
        yield conn
