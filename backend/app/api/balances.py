"""Portfolio balances calculated per year (FIFO open lots)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..db import get_session
from ..tax.service import build_balances

router = APIRouter(prefix="/api/balances", tags=["balances"])


@router.get("")
def balances(year: Optional[int] = None, session: Session = Depends(get_session)) -> dict:
    holdings = build_balances(session, year)
    total_cost = sum(h["coste_base_eur"] for h in holdings)
    return {
        "year": year,
        "holdings": holdings,
        "total_coste_base_eur": round(total_cost, 2),
        "num_activos": len(holdings),
    }
