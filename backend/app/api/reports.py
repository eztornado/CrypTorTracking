"""Tax report endpoints — two clean types:

A) Annual IRPF report across ALL accounts, for a fiscal year.
B) Per-wallet report: FIFO disposals settled in one wallet (fiscal totals) for a
   year, plus the recursive permuta lineage back to the value origin.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlmodel import Session

from ..db import get_session
from ..tax.report import render_lineage_pdf, render_report_pdf
from ..tax.service import build_lineage, build_report, build_traced_report, report_to_dict

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _pdf(content: bytes, filename: str) -> Response:
    return Response(content=content, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


_EVM = {"ethereum", "bsc", "base", "linea", "arbitrum", "polygon", "optimism", "avax", "hype"}


def _wallet_legend(session: Session) -> list[dict]:
    from sqlmodel import select as _select
    from ..models import Wallet

    out = []
    for w in session.exec(_select(Wallet).order_by(Wallet.id)).all():
        chain = w.chain.value if w.chain else None
        out.append({
            "nombre": w.label,
            "red": "EVM" if chain in _EVM else (chain or "—"),
            "direccion": w.address or "—",
        })
    return out


# ---- B) Per-wallet report (traced FIFO + lineage), scoped to a year ---------- #
@router.get("/by-wallet/{wallet_id}")
def report_by_wallet(
    wallet_id: int, year: Optional[int] = None, session: Session = Depends(get_session),
) -> dict:
    """Fiscal totals for the disposals that settled in this wallet (FIFO global so
    cost basis traces to the real acquisition), limited to ``year``."""
    return report_to_dict(build_traced_report(session, wallet_id, year))


@router.get("/by-wallet/{wallet_id}/pdf")
def report_by_wallet_pdf(
    wallet_id: int, year: Optional[int] = None, lineage: bool = True,
    session: Session = Depends(get_session),
) -> Response:
    """Per-wallet fiscal report; includes the full permuta provenance by default."""
    report = build_traced_report(session, wallet_id, year)
    lin = build_lineage(session, wallet_id, year) if lineage else None
    pdf = render_report_pdf(report, lineage=lin, wallets=_wallet_legend(session))
    return _pdf(pdf, f"informe_wallet_{wallet_id}_{year or 'todos'}.pdf")


@router.get("/by-wallet/{wallet_id}/lineage")
def report_by_wallet_lineage(
    wallet_id: int, year: Optional[int] = None, session: Session = Depends(get_session),
) -> dict:
    """Every permuta feeding this wallet's disposals, traced to its value origin."""
    return build_lineage(session, wallet_id, year)


@router.get("/by-wallet/{wallet_id}/lineage/pdf")
def report_by_wallet_lineage_pdf(
    wallet_id: int, year: Optional[int] = None, session: Session = Depends(get_session),
) -> Response:
    pdf = render_lineage_pdf(build_lineage(session, wallet_id, year))
    return _pdf(pdf, f"lineaje_wallet_{wallet_id}_{year or 'todos'}.pdf")


# ---- A) Annual IRPF report, all accounts ------------------------------------ #
@router.get("/{year}")
def report_json(year: int, session: Session = Depends(get_session)) -> dict:
    return report_to_dict(build_report(session, year))


@router.get("/{year}/pdf")
def report_pdf(year: int, session: Session = Depends(get_session)) -> Response:
    report = build_report(session, year)
    pdf = render_report_pdf(report, wallets=_wallet_legend(session))
    return _pdf(pdf, f"informe_fiscal_{year}.pdf")
