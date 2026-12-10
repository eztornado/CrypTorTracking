"""Balance reconciliation: FIFO cost, negative ledger and uncovered quantities."""
from __future__ import annotations

import sqlite3
from decimal import Decimal

from sqlmodel import Session, SQLModel, create_engine, select

from app.assets import get_or_create_asset
from app.maintenance import dedup_wrapped_legs
from app.models import Direction, Movement, TxType
from app.tax.service import (
    _balance_fingerprint,
    build_balances,
    clear_balance_cache,
)

from .helpers import add_tx, add_wallet, dt


def test_balance_cache_invalidates_when_values_change(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)

    first = build_balances(session, 2024)
    assert first["holdings"][0]["coste_base_eur"] == 10000.0

    mv = session.exec(select(Movement)).first()
    mv.value_eur = Decimal("20000")
    session.add(mv)
    session.commit()

    # No clear_balance_cache(): the commit hook must invalidate the cache.
    second = build_balances(session, 2024)
    assert second["holdings"][0]["coste_base_eur"] == 20000.0


def test_balance_fingerprint_changes_when_value_changes(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)
    before = _balance_fingerprint(session)

    mv = session.exec(select(Movement)).first()
    mv.value_eur = Decimal("20000")
    session.add(mv)
    session.commit()

    # No cache clear here: the fingerprint itself must detect the change.
    assert _balance_fingerprint(session) != before


def test_balance_cache_invalidates_from_another_connection(tmp_path) -> None:
    """An external SQLite edit must not wait for the TTL to be noticed."""
    db_path = tmp_path / "balances.sqlite"
    writer = create_engine(f"sqlite:///{db_path}")
    reader = create_engine(f"sqlite:///{db_path}")
    SQLModel.metadata.create_all(writer)
    try:
        with Session(writer) as s:
            w = add_wallet(s, "W")
            add_tx(s, dt(2024, 1, 1), TxType.DEPOSIT,
                   [("BTC", Direction.IN, "1", "10000")], w)
        writer.dispose()

        with Session(reader) as s:
            assert build_balances(s, 2024)["holdings"][0]["coste_base_eur"] == 10000.0

        # Bypass SQLAlchemy (and the commit hook): only PRAGMA data_version can
        # catch an edit made by another SQLite connection.
        con = sqlite3.connect(str(db_path))
        try:
            con.execute("UPDATE movements SET value_eur = '20000'")
            con.commit()
            row = con.execute("SELECT value_eur FROM movements").fetchone()
            assert row is not None
            assert Decimal(row[0]) == Decimal("20000")
        finally:
            con.close()

        with Session(reader) as s:
            second = build_balances(s, 2024)
        assert second["holdings"][0]["coste_base_eur"] == 20000.0
    finally:
        clear_balance_cache()
        writer.dispose()
        reader.dispose()


def test_dedup_wrapped_legs_clears_balance_cache(session: Session) -> None:
    w = add_wallet(session, "W")
    tx = add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
                [("ETH", Direction.IN, "1", "10000")], w)
    wrapped = get_or_create_asset(session, "WETH", chain=w.chain)
    wrapped.fifo_key = "ETH"
    session.add(wrapped)
    session.flush()
    session.add(Movement(
        transaction_id=tx.id,
        direction=Direction.IN,
        asset_id=wrapped.id,
        amount=Decimal("1"),
        value_eur=Decimal("10000"),
    ))
    session.commit()

    before = build_balances(session, 2024)
    assert before["holdings"][0]["cantidad"] == 2.0

    assert dedup_wrapped_legs(session) == 1

    # dedup_wrapped_legs must clear the cache itself; no explicit clear here.
    after = build_balances(session, 2024)
    assert after["holdings"][0]["cantidad"] == 1.0


def test_negative_balance_is_reported_not_silently_dropped(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.WITHDRAWAL,
           [("BTC", Direction.OUT, "1", None)], w)

    data = build_balances(session, 2024)
    assert data["holdings"] == []
    assert any("saldo negativo" in w for w in data["warnings"])


def test_quantity_without_fifo_lot_is_flagged(session: Session) -> None:
    w = add_wallet(session, "W")
    # A deposit marked internal by the matcher would not create a lot, but here
    # we simulate the reconciliation mismatch directly: ledger +1, no lot.
    add_tx(session, dt(2024, 1, 1), TxType.TRANSFER,
           [("BTC", Direction.IN, "1", None)], w)

    data = build_balances(session, 2024)
    btc = next(h for h in data["holdings"] if h["fifo_key"] == "BTC")
    assert btc["cantidad"] == 1.0
    assert btc["coste_base_eur"] == 0.0
    assert btc["cobertura_coste"] == 0.0
    assert any("sin lote FIFO" in w for w in data["warnings"])


def test_unpriced_lot_reduces_cost_coverage(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", None)], w)

    data = build_balances(session, 2024)
    btc = next(h for h in data["holdings"] if h["fifo_key"] == "BTC")
    assert btc["coste_base_eur"] == 0.0
    assert btc["cobertura_coste"] == 0.0
    assert any("no está valorada" in w for w in data["warnings"])
