"""Binance import: idempotency, sign handling and trade fee valuation."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlmodel import Session, select

from app.assets import get_or_create_asset
from app.ingest.binance import (
    BinanceRow,
    _purge_unmatched,
    get_or_create_binance_wallet,
    import_binance_rows,
)
from app.models import (
    Asset,
    Chain,
    Direction,
    Movement,
    Transaction,
    TxType,
)

from .helpers import dt


def row(when: datetime, op: str, coin: str, change: str, account: str = "Spot") -> BinanceRow:
    return BinanceRow(
        time=when, account=account, operation=op, coin=coin,
        change=Decimal(change), remark="",
    )


def movements_by_symbol(session: Session) -> dict[str, list[Movement]]:
    out: dict[str, list[Movement]] = {}
    for mv in session.exec(select(Movement)).all():
        asset = session.get(Asset, mv.asset_id)
        out.setdefault(asset.symbol, []).append(mv)
    return out


def test_reimporting_same_rows_is_idempotent(session: Session) -> None:
    rows = [row(dt(2024, 1, 1), "Deposit", "BTC", "1")]
    first = import_binance_rows(session, rows)
    assert first.transactions == 1
    assert first.skipped_existing == 0

    second = import_binance_rows(session, rows)
    assert second.transactions == 0
    assert second.skipped_existing == 1
    assert len(session.exec(select(Transaction)).all()) == 1


def test_negative_staking_purchase_is_transfer_not_income(session: Session) -> None:
    rows = [row(dt(2024, 1, 1), "Staking Purchase", "BTC", "-1")]
    result = import_binance_rows(session, rows)
    assert result.transactions == 1

    tx = session.exec(select(Transaction)).first()
    assert tx.type == TxType.TRANSFER
    mv = session.exec(select(Movement)).first()
    assert mv.direction == Direction.OUT
    assert mv.needs_price is False


def test_positive_staking_reward_is_income(session: Session) -> None:
    rows = [row(dt(2024, 1, 1), "Staking Rewards", "BTC", "0.01")]
    import_binance_rows(session, rows)

    tx = session.exec(select(Transaction)).first()
    assert tx.type == TxType.STAKING
    mv = session.exec(select(Movement)).first()
    assert mv.direction == Direction.IN
    assert mv.needs_price is True


def test_trade_fee_is_valued_per_unit_not_at_full_trade_value(session: Session) -> None:
    when = dt(2024, 1, 1)
    rows = [
        row(when, "Transaction Spend", "EUR", "-100"),
        row(when, "Transaction Buy", "BTC", "0.001"),
        row(when, "Transaction Fee", "BTC", "-0.0001"),
    ]
    result = import_binance_rows(session, rows)
    assert result.transactions == 1
    assert result.needs_price == 0

    by_symbol = movements_by_symbol(session)
    assert by_symbol["EUR"][0].value_eur == Decimal("100")
    assert by_symbol["BTC"][0].direction == Direction.IN
    assert by_symbol["BTC"][0].value_eur == Decimal("100")
    fee = next(m for m in by_symbol["BTC"] if m.direction == Direction.FEE)
    # 0.0001 BTC at 100/0.001 = 100,000 EUR/BTC -> 10 EUR, not 100 EUR.
    assert fee.value_eur == Decimal("10.0000000000")


def test_convert_pairs_debit_first_and_sets_eur_value(session: Session) -> None:
    rows = [
        row(dt(2024, 1, 1, 12), "Binance Convert", "EUR", "-100"),
        row(dt(2024, 1, 1, 12) .replace(second=1), "Binance Convert", "BTC", "0.001"),
    ]
    result = import_binance_rows(session, rows)
    assert result.transactions == 1
    assert result.needs_price == 0

    by_symbol = movements_by_symbol(session)
    assert by_symbol["EUR"][0].value_eur == Decimal("100")
    assert by_symbol["BTC"][0].value_eur == Decimal("100")


def test_eur_fee_only_is_not_used_as_trade_value(session: Session) -> None:
    when = dt(2024, 1, 1)
    rows = [
        row(when, "Transaction Buy", "BTC", "0.001"),
        row(when, "Transaction Sold", "ETH", "-0.01"),
        row(when, "Transaction Fee", "EUR", "-0.5"),
    ]
    result = import_binance_rows(session, rows)
    assert result.transactions == 1

    by_symbol = movements_by_symbol(session)
    # The EUR fee has its own value, but it must not become the trade value.
    assert by_symbol["EUR"][0].value_eur == Decimal("0.5")
    assert by_symbol["BTC"][0].needs_price is True
    assert by_symbol["ETH"][0].needs_price is True


def _add_legacy_tx(
    session: Session,
    when: datetime,
    ttype: TxType,
    external_id: str | None,
    legs: list[tuple[str, Direction, str, str | None]],
) -> Transaction:
    """Simulate a transaction written by the previous importer."""
    wallet = get_or_create_binance_wallet(session)
    tx = Transaction(
        datetime_utc=when, type=ttype, wallet_id=wallet.id, source="binance",
        external_id=external_id,
    )
    session.add(tx)
    session.flush()
    for coin, direction, amount, value in legs:
        asset = get_or_create_asset(session, coin, chain=Chain.BINANCE)
        session.add(Movement(
            transaction_id=tx.id, direction=direction, asset_id=asset.id,
            amount=Decimal(amount),
            value_eur=Decimal(value) if value is not None else None,
            price_eur=(Decimal(value) / Decimal(amount)) if value is not None else None,
            price_source="binance_eur" if value is not None else None,
            needs_price=value is None,
        ))
    session.commit()
    return tx


def test_reimport_adopts_legacy_spot_trade_and_repairs_fee(session: Session) -> None:
    when = dt(2024, 1, 1)
    _add_legacy_tx(
        session, when, TxType.TRADE, None,
        [
            ("EUR", Direction.OUT, "100", "100"),
            ("BTC", Direction.IN, "0.001", "100"),
            # The old importer duplicated the full EUR trade value on the fee.
            ("BTC", Direction.FEE, "0.0001", "100"),
        ],
    )

    rows = [
        row(when, "Transaction Spend", "EUR", "-100"),
        row(when, "Transaction Buy", "BTC", "0.001"),
        row(when, "Transaction Fee", "BTC", "-0.0001"),
    ]
    result = import_binance_rows(session, rows)

    assert result.transactions == 0
    assert result.adopted_legacy == 1
    assert len(session.exec(select(Transaction)).all()) == 1
    tx = session.exec(select(Transaction)).first()
    assert tx.external_id is not None and tx.external_id.startswith("binance:trade:")
    fee = session.exec(
        select(Movement).where(Movement.direction == Direction.FEE)
    ).first()
    assert fee.value_eur == Decimal("10.0000000000")


def test_reimport_adopts_legacy_convert_without_duplicating(session: Session) -> None:
    when = dt(2024, 1, 1, 12)
    _add_legacy_tx(
        session, when, TxType.TRADE,
        f"convert:{when.isoformat()}:EUR->BTC",
        [
            ("EUR", Direction.OUT, "100", "100"),
            ("BTC", Direction.IN, "0.001", "100"),
        ],
    )
    rows = [
        row(when, "Binance Convert", "EUR", "-100"),
        row(when.replace(second=1), "Binance Convert", "BTC", "0.001"),
    ]
    result = import_binance_rows(session, rows)

    assert result.transactions == 0
    assert result.adopted_legacy == 1
    assert len(session.exec(select(Transaction)).all()) == 1


def test_reimport_adopts_legacy_single_row(session: Session) -> None:
    when = dt(2024, 1, 1)
    _add_legacy_tx(
        session, when, TxType.DEPOSIT, None,
        [("BTC", Direction.IN, "1", None)],
    )
    result = import_binance_rows(session, [row(when, "Deposit", "BTC", "1")])

    assert result.transactions == 0
    assert result.adopted_legacy == 1
    assert len(session.exec(select(Transaction)).all()) == 1


def test_purge_unmatched_removes_orphan_legacy_movements(session: Session) -> None:
    _add_legacy_tx(
        session, dt(2024, 1, 1), TxType.DEPOSIT, None,
        [("BTC", Direction.IN, "1", "10000")],
    )
    orphan = session.exec(select(Movement)).first()

    _purge_unmatched(session, [orphan])
    session.commit()

    assert session.exec(select(Movement)).first() is None
