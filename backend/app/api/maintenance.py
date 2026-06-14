"""On-demand data-integrity maintenance."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..db import get_session
from ..maintenance import run_all

router = APIRouter(prefix="/api/maintenance", tags=["maintenance"])


@router.post("/clean")
def clean(session: Session = Depends(get_session)) -> dict:
    """Re-pool grouped assets and de-duplicate wrapped-token legs. Idempotent."""
    return run_all(session)
