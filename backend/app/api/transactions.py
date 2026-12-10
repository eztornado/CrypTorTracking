"""Transaction & movement listing + manual valuation editing."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlmodel import Session, select

from ..db import get_session
from ..models import Asset, Direction, Movement, Transaction, TxType, Wallet

router = APIRouter(prefix="/api/transactions", tags=["transactions"])


class MovementOut(BaseModel):
    id: int
    direction: Direction
    symbol: str
    asset_id: int
    amount: Decimal
    value_eur: Optional[Decimal]
    price_eur: Optional[Decimal]
    price_source: Optional[str]
    price_is_manual: bool
    needs_price: bool


class TransactionOut(BaseModel):
    id: int
    datetime_utc: datetime
    type: TxType
    source: str
    wallet_id: Optional[int]
    wallet_label: Optional[str]
    tx_hash: Optional[str]
    notes: Optional[str]
    movements: list[MovementOut]


class MovementValuation(BaseModel):
    value_eur: Decimal


@router.get("", response_model=list[TransactionOut])
def list_transactions(
    session: Session = Depends(get_session),
    year: Optional[int] = None,
    wallet_id: Optional[int] = None,
    asset: Optional[str] = None,
    type: Optional[TxType] = None,
    needs_price: Optional[bool] = None,
    limit: int = Query(200, le=2000),
    offset: int = 0,
) -> list[TransactionOut]:
    stmt = select(Transaction)
    if wallet_id is not None:
        stmt = stmt.where(Transaction.wallet_id == wallet_id)
    if type is not None:
        stmt = stmt.where(Transaction.type == type)
    if year is not None:
        stmt = stmt.where(
            Transaction.datetime_utc >= datetime(year, 1, 1),
            Transaction.datetime_utc < datetime(year + 1, 1, 1),
        )
    stmt = stmt.order_by(Transaction.datetime_utc.desc()).offset(offset).limit(limit)
    txs = session.exec(stmt).all()

    wallet_labels = dict(session.exec(select(Wallet.id, Wallet.label)).all())
    asset_filter = asset.upper() if asset else None

    out: list[TransactionOut] = []
    for tx in txs:
        movements: list[MovementOut] = []
        match_asset = asset_filter is None
        for mv in tx.movements:
            a = session.get(Asset, mv.asset_id)
            if asset_filter and a.symbol == asset_filter:
                match_asset = True
            if needs_price is not None and mv.needs_price != needs_price:
                continue
            movements.append(MovementOut(
                id=mv.id, direction=mv.direction, symbol=a.symbol, asset_id=a.id,
                amount=mv.amount, value_eur=mv.value_eur, price_eur=mv.price_eur,
                price_source=mv.price_source, price_is_manual=mv.price_is_manual,
                needs_price=mv.needs_price,
            ))
        if not match_asset:
            continue
        out.append(TransactionOut(
            id=tx.id, datetime_utc=tx.datetime_utc, type=tx.type, source=tx.source,
            wallet_id=tx.wallet_id, wallet_label=wallet_labels.get(tx.wallet_id),
            tx_hash=tx.tx_hash, notes=tx.notes, movements=movements,
        ))
    return out


@router.patch("/movements/{movement_id}/valuation", response_model=MovementOut)
def set_movement_valuation(
    movement_id: int,
    body: MovementValuation,
    session: Session = Depends(get_session),
) -> MovementOut:
    """Manually set the EUR value of a movement (overrides automatic pricing)."""
    mv = session.get(Movement, movement_id)
    if not mv:
        raise HTTPException(404, "Movimiento no encontrado.")
    mv.value_eur = body.value_eur
    mv.price_eur = (body.value_eur / mv.amount) if mv.amount else None
    mv.price_source = "manual"
    mv.price_is_manual = True
    mv.needs_price = False
    session.add(mv)
    session.commit()
    from ..tax.service import clear_balance_cache
    clear_balance_cache()
    session.refresh(mv)
    a = session.get(Asset, mv.asset_id)
    return MovementOut(
        id=mv.id, direction=mv.direction, symbol=a.symbol, asset_id=a.id,
        amount=mv.amount, value_eur=mv.value_eur, price_eur=mv.price_eur,
        price_source=mv.price_source, price_is_manual=mv.price_is_manual,
        needs_price=mv.needs_price,
    )
