"""Tax report endpoints (JSON + PDF)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlmodel import Session

from ..db import get_session
from ..tax.report import render_report_pdf
from ..tax.service import build_report, report_to_dict

router = APIRouter(prefix="/api/reports", tags=["reports"])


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
