"""Portfolio balances calculated per year (ledger quantity + FIFO cost basis)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..db import get_session
from ..tax.service import build_balances

router = APIRouter(prefix="/api/balances", tags=["balances"])


@router.get("")
def balances(year: Optional[int] = None, session: Session = Depends(get_session)) -> dict:
    data = build_balances(session, year)
    return {"year": year, **data}
