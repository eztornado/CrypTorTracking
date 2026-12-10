"""File imports (Binance XLSX for now)."""
from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlmodel import Session

from ..db import get_session
from ..ingest.binance import import_binance_file

router = APIRouter(prefix="/api/imports", tags=["imports"])


@router.post("/binance")
async def import_binance(
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
) -> dict:
    if not file.filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Sube el export .xlsx de Binance (user operation detail).")
    data = await file.read()
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=True) as tmp:
        tmp.write(data)
        tmp.flush()
        try:
            result = import_binance_file(session, Path(tmp.name))
        except Exception as exc:  # surface parse errors clearly
            raise HTTPException(422, f"No se pudo procesar el fichero: {exc}") from exc
    return {
        "transactions": result.transactions,
        "movements": result.movements,
        "needs_price": result.needs_price,
        "skipped_existing": result.skipped_existing,
        "adopted_legacy": result.adopted_legacy,
        "warnings": result.warnings,
    }
