"""Tax report endpoints (JSON + PDF)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlmodel import Session

from ..db import get_session
from ..tax.report import render_report_pdf
from ..tax.service import build_report, report_to_dict

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/scoped")
def report_scoped_json(
    source: Optional[str] = None,
    year: Optional[int] = None,
    session: Session = Depends(get_session),
) -> dict:
    """FIFO report restricted to one ledger (e.g. source=binance) and/or year.

    For the Spanish-residency case: source=binance resolves FIFO only over the
    declared Binance moves, valuing crypto deposits at historical market price.
    """
    return report_to_dict(build_report(session, year, source))


@router.get("/scoped/pdf")
def report_scoped_pdf(
    source: Optional[str] = None,
    year: Optional[int] = None,
    session: Session = Depends(get_session),
) -> Response:
    report = build_report(session, year, source)
    pdf = render_report_pdf(report)
    tag = source or "todos"
    return Response(
        content=pdf, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="informe_{tag}.pdf"'},
    )


@router.get("/{year}")
def report_json(year: int, session: Session = Depends(get_session)) -> dict:
    report = build_report(session, year)
    return report_to_dict(report)


@router.get("/{year}/pdf")
def report_pdf(year: int, session: Session = Depends(get_session)) -> Response:
    report = build_report(session, year)
    pdf = render_report_pdf(report)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="informe_fiscal_{year}.pdf"'},
    )
