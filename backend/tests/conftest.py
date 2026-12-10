"""Shared pytest fixtures: an isolated in-memory SQLite database per test."""
from __future__ import annotations

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app import models  # noqa: F401  (populate SQLModel.metadata)
from app.tax.service import clear_balance_cache


@pytest.fixture(autouse=True)
def _clear_balance_caches():
    """Keep the module-global balance caches isolated between tests."""
    clear_balance_cache()
    yield
    clear_balance_cache()


@pytest.fixture()
def session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
