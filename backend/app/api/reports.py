"""Tax report endpoints (JSON + PDF)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlmodel import Session

from ..db import get_session
from ..tax.report import render_report_pdf
from ..tax.service import build_report, build_traced_report, report_to_dict

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _scoped(session: Session, source: Optional[str], year: Optional[int], mode: str):
    # mode="isolated": FIFO only over `source` moves (deposits valued at market).
    # mode="traced":   GLOBAL FIFO, report only `source` disposals (exact cost).
    if mode == "traced" and source:
        return build_traced_report(session, source, year)
    return build_report(session, year, source)


@router.get("/residency")
def report_residency(
    until: Optional[str] = None,
    session: Session = Depends(get_session),
) -> dict:
    """All taxable disposals up to the residency cutoff (default: last Binance
    movement). FIFO runs over full history; cost basis is intact."""
    from datetime import datetime
    from sqlmodel import func, select as _select
    from ..models import Transaction

    if until:
        cutoff = datetime.fromisoformat(until)
    else:
        cutoff = session.exec(
            _select(func.max(Transaction.datetime_utc)).where(Transaction.source == "binance")
        ).one()
    report = build_report(session, until=cutoff)
    data = report_to_dict(report)
    data["corte_residencia"] = cutoff.isoformat() if cutoff else None
    return data


@router.get("/residency/pdf")
def report_residency_pdf(
    until: Optional[str] = None,
    session: Session = Depends(get_session),
) -> Response:
    from datetime import datetime
    from sqlmodel import func, select as _select
    from ..models import Transaction
    from ..tax.service import build_balances

    if until:
        cutoff = datetime.fromisoformat(until)
    else:
        cutoff = session.exec(
            _select(func.max(Transaction.datetime_utc)).where(Transaction.source == "binance")
        ).one()
    report = build_report(session, until=cutoff)
    holdings = build_balances(session)
    pdf = render_report_pdf(report, holdings=holdings[:40])
    return Response(
        content=pdf, media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="informe_residencia.pdf"'},
    )


@router.get("/scoped")
def report_scoped_json(
    source: Optional[str] = None,
    year: Optional[int] = None,
    mode: str = "isolated",
    session: Session = Depends(get_session),
) -> dict:
    """FIFO report restricted to one ledger (e.g. source=binance) and/or year.

    mode=isolated values crypto deposits at historical market price; mode=traced
    runs global FIFO so cost basis traces to the real on-chain acquisition.
    """
    return report_to_dict(_scoped(session, source, year, mode))


@router.get("/scoped/pdf")
def report_scoped_pdf(
    source: Optional[str] = None,
    year: Optional[int] = None,
    mode: str = "isolated",
    session: Session = Depends(get_session),
) -> Response:
    report = _scoped(session, source, year, mode)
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
