"""Tax report endpoints (JSON + PDF)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlmodel import Session

from ..db import get_session
from ..tax.report import render_report_pdf
from ..tax.service import build_lineage, build_report, build_traced_report, report_to_dict

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _scoped(session: Session, source: Optional[str], year: Optional[int], mode: str):
    # mode="isolated": FIFO only over `source` moves (deposits valued at market).
    # mode="traced":   GLOBAL FIFO, report only `source` disposals (exact cost).
    if mode == "traced" and source:
        return build_traced_report(session, source, year)
    return build_report(session, year, source)


@router.get("/residency")
def report_residency(session: Session = Depends(get_session)) -> dict:
    """Spanish-residency justification: ONLY the disposals settled on Binance
    (what must be justified as income), with cost basis traced to their real
    on-chain acquisitions. Unrelated on-chain trades are excluded."""
    report = build_traced_report(session, "binance")
    return report_to_dict(report)


@router.get("/lineage")
def report_lineage(session: Session = Depends(get_session)) -> dict:
    """Full FIFO provenance: every permuta that fed the Binance-sold assets,
    traced back to its value origin (stablecoin/fiat/deposit)."""
    return build_lineage(session, "binance")


@router.get("/lineage/pdf")
def report_lineage_pdf(session: Session = Depends(get_session)) -> Response:
    from ..tax.report import render_lineage_pdf

    pdf = render_lineage_pdf(build_lineage(session, "binance"))
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="lineaje_permutas.pdf"'})


@router.get("/residency/pdf")
def report_residency_pdf(session: Session = Depends(get_session)) -> Response:
    report = build_traced_report(session, "binance")
    pdf = render_report_pdf(report)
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
