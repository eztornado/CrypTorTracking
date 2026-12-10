"""FIFO engine correctness: lots, swaps, missing values, internal transfers."""
from __future__ import annotations

from decimal import Decimal

from sqlmodel import Session

from app.models import Direction, TxType
from app.tax.service import build_balances, build_report

from .helpers import add_tx, add_wallet, dt

ZERO = Decimal("0")


def test_simple_gain(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)
    add_tx(session, dt(2024, 2, 1), TxType.TRADE,
           [("BTC", Direction.OUT, "1", "15000"),
            ("EUR", Direction.IN, "15000", "15000")], w)

    report = build_report(session, 2024)
    assert report.spot.gain_eur == Decimal("5000")
    assert report.capital_gains_total == Decimal("5000")
    assert report.incomplete_disposals == []


def test_fifo_consumes_oldest_lot_and_balances_use_fifo_cost(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)
    add_tx(session, dt(2024, 1, 2), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "20000")], w)
    add_tx(session, dt(2024, 2, 1), TxType.TRADE,
           [("BTC", Direction.OUT, "1.5", "45000"),
            ("EUR", Direction.IN, "45000", "45000")], w)

    report = build_report(session, 2024)
    # 1 BTC @ 10k + 0.5 BTC @ 20k = 20k cost, 45k proceeds.
    assert report.spot.cost_eur == Decimal("20000")
    assert report.spot.gain_eur == Decimal("25000")

    balances = build_balances(session, 2024)
    btc = next(h for h in balances["holdings"] if h["fifo_key"] == "BTC")
    assert btc["cantidad"] == 0.5
    # Remaining 0.5 BTC is from the 20k lot -> 10k cost (FIFO), not the 15k
    # average acquisition price (which would give 7.5k).
    assert btc["coste_base_eur"] == 10000.0


def test_crypto_to_crypto_swap_has_same_value_on_both_legs(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("ETH", Direction.IN, "1", "1000")], w)
    add_tx(session, dt(2024, 2, 1), TxType.TRADE,
           [("ETH", Direction.OUT, "1", "2000"),
            ("SOL", Direction.IN, "10", "2000")], w)

    report = build_report(session, 2024)
    assert report.spot.proceeds_eur == Decimal("2000")
    assert report.spot.cost_eur == Decimal("1000")
    assert report.spot.gain_eur == Decimal("1000")

    balances = build_balances(session, 2024)
    sol = next(h for h in balances["holdings"] if h["fifo_key"] == "SOL")
    assert sol["coste_base_eur"] == 2000.0


def test_missing_sale_price_is_excluded_from_headline_total(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)
    add_tx(session, dt(2024, 2, 1), TxType.TRADE,
           [("BTC", Direction.OUT, "1", None)], w)

    report = build_report(session, 2024)
    assert report.spot.gain_eur == ZERO
    assert report.provisional.gain_eur == Decimal("-10000")
    assert report.capital_gains_total == ZERO
    assert report.capital_gains_provisional == Decimal("-10000")
    assert len(report.incomplete_disposals) == 1
    assert report.incomplete_disposals[0]["motivo"] == "sin_precio_venta"
    assert report.rows_needing_price == 1
    assert any("sin valorar" in w for w in report.warnings)


def test_untraced_sale_is_flagged_and_not_costed_at_zero(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 2, 1), TxType.TRADE,
           [("BTC", Direction.OUT, "1", "15000")], w)

    report = build_report(session, 2024)
    assert report.spot.gain_eur == ZERO
    assert report.provisional.gain_eur == Decimal("15000")
    assert report.untraced == [{"activo": "BTC", "cantidad_sin_origen": 1.0}]
    assert report.incomplete_disposals[0]["motivo"] == "sin_coste_adquisicion"
    assert any("desconocido" in w for w in report.warnings)


def test_internal_transfer_between_own_wallets_keeps_lot(session: Session) -> None:
    a = add_wallet(session, "A")
    b = add_wallet(session, "B")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], a)
    add_tx(session, dt(2024, 1, 2), TxType.WITHDRAWAL,
           [("BTC", Direction.OUT, "1", None)], a)
    add_tx(session, dt(2024, 1, 3), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", None)], b)

    report = build_report(session, 2024)
    assert report.spot.gain_eur == ZERO
    assert report.internal_transfers_matched == 1

    balances = build_balances(session, 2024)
    btc = next(h for h in balances["holdings"] if h["fifo_key"] == "BTC")
    assert btc["cantidad"] == 1.0
    assert btc["coste_base_eur"] == 10000.0


def test_same_wallet_roundtrip_keeps_original_cost(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1, 10), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)
    add_tx(session, dt(2024, 1, 1, 11), TxType.WITHDRAWAL,
           [("BTC", Direction.OUT, "1", None)], w)
    add_tx(session, dt(2024, 1, 1, 12), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", None)], w)

    report = build_report(session, 2024)
    assert report.spot.gain_eur == ZERO

    balances = build_balances(session, 2024)
    btc = next(h for h in balances["holdings"] if h["fifo_key"] == "BTC")
    assert btc["coste_base_eur"] == 10000.0


def test_unmatched_withdrawal_reports_removed_cost(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)
    add_tx(session, dt(2024, 2, 1), TxType.WITHDRAWAL,
           [("BTC", Direction.OUT, "1", None)], w)

    report = build_report(session, 2024)
    assert report.spot.gain_eur == ZERO
    assert len(report.removed_withdrawals) == 1
    assert report.removed_withdrawals[0]["coste_base_eur"] == 10000.0
    assert any("salidas no fiscales" in w for w in report.warnings)

    balances = build_balances(session, 2024)
    assert balances["holdings"] == []


def test_same_timestamp_ordering_is_deterministic(session: Session) -> None:
    w = add_wallet(session, "W")
    when = dt(2024, 1, 1)
    add_tx(session, when, TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)
    add_tx(session, when, TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "20000")], w)
    add_tx(session, dt(2024, 2, 1), TxType.TRADE,
           [("BTC", Direction.OUT, "1", "15000")], w)

    report = build_report(session, 2024)
    # First inserted lot (10k) is consumed, not the second one.
    assert report.spot.cost_eur == Decimal("10000")
    assert report.spot.gain_eur == Decimal("5000")
