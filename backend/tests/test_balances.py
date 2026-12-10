"""Balance reconciliation: FIFO cost, negative ledger and uncovered quantities."""
from __future__ import annotations

from decimal import Decimal

from sqlmodel import Session, select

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
    clear_balance_cache()  # write endpoints do this after committing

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
