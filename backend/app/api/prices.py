"""Price resolution + manual valuation overrides."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from ..db import get_session
from ..models import Asset, Movement, PriceOverride, Transaction
from ..pricing.service import value_missing_movements

router = APIRouter(prefix="/api/prices", tags=["prices"])


class MissingPrice(BaseModel):
    movement_id: int
    transaction_id: int
    symbol: str
    asset_id: int
    amount: Decimal
    day: date


class OverrideIn(BaseModel):
    asset_id: int
    day: date
    price_eur: Decimal
    note: Optional[str] = None


@router.get("/missing", response_model=list[MissingPrice])
def list_missing(session: Session = Depends(get_session), limit: int = 500) -> list[MissingPrice]:
    rows = session.exec(
        select(Movement, Transaction, Asset)
        .join(Transaction, Movement.transaction_id == Transaction.id)
        .join(Asset, Movement.asset_id == Asset.id)
        .where(Movement.needs_price == True)  # noqa: E712
        .limit(limit)
    ).all()
    return [
        MissingPrice(
            movement_id=mv.id, transaction_id=tx.id, symbol=a.symbol, asset_id=a.id,
            amount=mv.amount, day=tx.datetime_utc.date(),
        )
        for mv, tx, a in rows
    ]


@router.post("/resolve")
def resolve_prices(session: Session = Depends(get_session)) -> dict:
    """Auto-fill EUR valuations for all movements still missing a price."""
    return value_missing_movements(session)


@router.post("/override")
def set_override(body: OverrideIn, session: Session = Depends(get_session)) -> dict:
    """Pin a manual EUR price for an asset on a day; reused by future pricing."""
    asset = session.get(Asset, body.asset_id)
    if not asset:
        raise HTTPException(404, "Activo no encontrado.")
    existing = session.exec(
        select(PriceOverride).where(
            PriceOverride.asset_id == body.asset_id, PriceOverride.day == body.day
        )
    ).first()
    if existing:
        existing.price_eur, existing.note = body.price_eur, body.note
        session.add(existing)
    else:
        session.add(PriceOverride(
            asset_id=body.asset_id, day=body.day, price_eur=body.price_eur, note=body.note
        ))
    # Apply to matching movements that still need a price.
    movements = session.exec(
        select(Movement)
        .join(Transaction, Movement.transaction_id == Transaction.id)
        .where(
            Movement.asset_id == body.asset_id,
            Movement.needs_price == True,  # noqa: E712
            Transaction.datetime_utc >= datetime(body.day.year, body.day.month, body.day.day),
            Transaction.datetime_utc < datetime(body.day.year, body.day.month, body.day.day, 23, 59, 59),
        )
    ).all()
    applied = 0
    for mv in movements:
        mv.value_eur = (body.price_eur * mv.amount)
        mv.price_eur = body.price_eur
        mv.price_source = "manual"
        mv.price_is_manual = True
        mv.needs_price = False
        session.add(mv)
        applied += 1
    session.commit()
    from ..tax.service import clear_balance_cache
    clear_balance_cache()
    return {"ok": True, "movements_updated": applied}
