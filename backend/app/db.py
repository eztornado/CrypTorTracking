"""Database engine + session helpers (SQLite via SQLModel)."""
from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from .config import settings

# check_same_thread=False so FastAPI's threadpool can share the connection pool.
engine = create_engine(
    settings.database_url,
    echo=False,
    connect_args={"check_same_thread": False},
)


if engine.dialect.name == "sqlite":

    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_connection, connection_record) -> None:  # noqa: ARG001
        """Reduce lock errors between API requests and background syncs."""
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


def init_db() -> None:
    """Create all tables. Safe to call repeatedly (idempotent)."""
    # Import models so SQLModel.metadata is populated before create_all.
    from . import models  # noqa: F401

    SQLModel.metadata.create_all(engine)
    _migrate()


# Lightweight additive migrations for SQLite (create_all won't add columns to an
# existing table). Each entry: (table, column, column DDL).
_ADD_COLUMNS = [
    ("wallets", "sync_status", "VARCHAR DEFAULT 'idle'"),
    ("wallets", "sync_detail", "VARCHAR"),
    ("assets", "is_nft", "BOOLEAN DEFAULT 0"),
]


def _migrate() -> None:
    from sqlalchemy import text

    with engine.begin() as conn:
        for table, column, ddl in _ADD_COLUMNS:
            cols = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            if column not in cols:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


def get_session() -> Iterator[Session]:
    """FastAPI dependency yielding a session."""
    with Session(engine) as session:
        yield session
