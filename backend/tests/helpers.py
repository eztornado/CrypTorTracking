"""Tiny builders for ledger transactions in tests."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable, Optional

from sqlmodel import Session, select

from app.assets import get_or_create_asset
from app.models import (
    Chain,
    Direction,
    Movement,
    Transaction,
    TxType,
    Wallet,
    WalletKind,
)

ZERO = Decimal("0")


def dt(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


def add_wallet(
    session: Session,
    label: str,
    chain: Chain = Chain.MANUAL,
    kind: WalletKind = WalletKind.MANUAL,
) -> Wallet:
    w = Wallet(label=label, chain=chain, kind=kind)
    session.add(w)
    session.flush()
    return w


def add_tx(
    session: Session,
    when: datetime,
    tx_type: TxType,
    legs: Iterable[tuple[str, Direction, str | Decimal, Optional[str | Decimal]]],
    wallet: Optional[Wallet] = None,
    source: str = "test",
    tx_hash: Optional[str] = None,
) -> Transaction:
    """Add one transaction. ``legs`` = (symbol, direction, amount, value_eur).

    ``value_eur`` is the EUR value of the whole leg; ``None`` means unvalued.
    """
    if wallet is None:
        wallet = session.exec(
            select(Wallet).where(Wallet.label == "Test")
        ).first()
        if wallet is None:
            wallet = add_wallet(session, "Test")

    tx = Transaction(
        datetime_utc=when,
        type=tx_type,
        wallet_id=wallet.id,
        source=source,
        tx_hash=tx_hash,
    )
    session.add(tx)
    session.flush()

    for symbol, direction, amount, value in legs:
        asset = get_or_create_asset(session, symbol, chain=wallet.chain)
        mv = Movement(
            transaction_id=tx.id,
            direction=direction,
            asset_id=asset.id,
            amount=Decimal(amount),
            value_eur=Decimal(value) if value is not None else None,
            needs_price=value is None,
        )
        session.add(mv)
    session.commit()
    return tx
