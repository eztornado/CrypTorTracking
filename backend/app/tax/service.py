"""Build the Spanish tax report from stored ledger data.

FIFO runs across the *entire* history (lots carry across years); we then report
only the disposals and income that fall inside the requested fiscal year — the
same way CoinTracking's yearly report behaves.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from sqlmodel import Session, select

from ..models import Asset, Movement, Transaction, TxType
from .fifo import (
    DisposalRow,
    FifoResult,
    IncomeRow,
    LedgerEvent,
    run_fifo,
)

ZERO = Decimal("0")

INCOME_LABELS = {
    TxType.AIRDROP: "airdrops",
    TxType.MINING: "mineria_no_comercial",
    TxType.LENDING: "prestamos",
    TxType.DIVIDEND: "dividendos",
    TxType.INCOME: "otros_ingresos",
    TxType.INTEREST: "intereses",
    TxType.REWARD: "recompensas_bonus",
    TxType.MASTERNODE: "masternodes",
    TxType.LIQUIDITY_REWARD: "recompensas_liquidez",
    TxType.STAKING: "recompensas_staking",
}


@dataclass
class GainBucket:
    proceeds_eur: Decimal = ZERO
    cost_eur: Decimal = ZERO

    @property
    def gain_eur(self) -> Decimal:
        return self.proceeds_eur - self.cost_eur

    def add(self, row: DisposalRow) -> None:
        self.proceeds_eur += row.proceeds_eur
        self.cost_eur += row.cost_basis_eur


@dataclass
class AssetDetail:
    fifo_key: str
    symbol: str
    rows: list[DisposalRow] = field(default_factory=list)

    @property
    def cost_eur(self) -> Decimal:
        return sum((r.cost_basis_eur for r in self.rows), ZERO)

    @property
    def proceeds_eur(self) -> Decimal:
        return sum((r.proceeds_eur for r in self.rows), ZERO)

    @property
    def gain_eur(self) -> Decimal:
        return sum((r.gain_eur for r in self.rows), ZERO)


@dataclass
class TaxReport:
    year: int
    spot: GainBucket = field(default_factory=GainBucket)
    gifts_sent: GainBucket = field(default_factory=GainBucket)
    income_taxable: dict[str, Decimal] = field(default_factory=dict)
    income_nontaxable: Decimal = ZERO
    lost_eur: Decimal = ZERO
    stolen_eur: Decimal = ZERO
    details: list[AssetDetail] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rows_needing_price: int = 0

    @property
    def capital_gains_total(self) -> Decimal:
        return self.spot.gain_eur + self.gifts_sent.gain_eur

    @property
    def income_taxable_total(self) -> Decimal:
        return sum(self.income_taxable.values(), ZERO)


CENT = Decimal("0.01")


def _eur(value: Decimal) -> float:
    return float(value.quantize(CENT))


def report_to_dict(report: "TaxReport") -> dict:
    """JSON-friendly summary mirroring CoinTracking's report sections."""
    return {
        "year": report.year,
        "resumen": {
            "ganancias_capital": {
                "al_contado": {
                    "precio_venta": _eur(report.spot.proceeds_eur),
                    "coste_adquisicion": _eur(report.spot.cost_eur),
                    "ganancia": _eur(report.spot.gain_eur),
                },
                "regalos_enviados": {
                    "precio_venta": _eur(report.gifts_sent.proceeds_eur),
                    "coste_adquisicion": _eur(report.gifts_sent.cost_eur),
                    "ganancia": _eur(report.gifts_sent.gain_eur),
                },
                "total": _eur(report.capital_gains_total),
                "nota": "Introducir en la declaración de IRPF (base del ahorro).",
            },
            "ingresos_generales": {
                k: _eur(v) for k, v in sorted(report.income_taxable.items())
            } | {"total": _eur(report.income_taxable_total)},
            "ingresos_no_imponibles": _eur(report.income_nontaxable),
            "otros": {
                "monedas_perdidas": _eur(report.lost_eur),
                "monedas_robadas": _eur(report.stolen_eur),
            },
        },
        "detalle_por_activo": [
            {
                "activo": d.symbol,
                "fifo_key": d.fifo_key,
                "coste_eur": _eur(d.cost_eur),
                "ingresos_eur": _eur(d.proceeds_eur),
                "ganancia_eur": _eur(d.gain_eur),
                "operaciones": [
                    {
                        "cantidad": float(r.quantity),
                        "fecha_adquisicion": r.acquired_at.date().isoformat() if r.acquired_at else None,
                        "fecha_venta": r.sold_at.date().isoformat(),
                        "origen_compra": r.buy_source,
                        "origen_venta": r.sell_source,
                        "base_coste_eur": _eur(r.cost_basis_eur),
                        "ingresos_eur": _eur(r.proceeds_eur),
                        "beneficio_eur": _eur(r.gain_eur),
                        "categoria": r.category,
                        "sin_precio": r.needs_price,
                    }
                    for r in d.rows
                ],
            }
            for d in report.details
        ],
        "avisos": report.warnings,
        "filas_sin_precio": report.rows_needing_price,
    }


def load_events(session: Session) -> list[LedgerEvent]:
    """Flatten every Transaction+Movement into engine events."""
    rows = session.exec(
        select(Movement, Transaction, Asset)
        .join(Transaction, Movement.transaction_id == Transaction.id)
        .join(Asset, Movement.asset_id == Asset.id)
        .order_by(Transaction.datetime_utc)
    ).all()
    events: list[LedgerEvent] = []
    for mv, tx, asset in rows:
        events.append(LedgerEvent(
            when=tx.datetime_utc,
            tx_type=tx.type,
            direction=mv.direction,
            fifo_key=asset.fifo_key or asset.symbol,
            symbol=asset.symbol,
            amount=mv.amount,
            value_eur=mv.value_eur,
            source=tx.source,
            is_fiat=asset.is_fiat,
            movement_id=mv.id,
        ))
    return events


def build_balances(session: Session, year: int | None = None) -> list[dict]:
    """Per-asset holdings (quantity + cost basis) at the end of ``year``.

    Holdings come from the FIFO open lots after replaying every event up to the
    cutoff, so the cost basis reflects the actual unsold lots.
    """
    events = load_events(session)
    if year is not None:
        cutoff_year = year
        events = [e for e in events if e.when.year <= cutoff_year]
    fifo = run_fifo(events)

    out: list[dict] = []
    symbol_by_key: dict[str, str] = {e.fifo_key: e.symbol for e in events}
    for key, lots in fifo.open_lots.items():
        qty = sum((lot.remaining for lot in lots), ZERO)
        if qty <= 0:
            continue
        cost = sum((lot.remaining * lot.cost_per_unit for lot in lots), ZERO)
        out.append({
            "fifo_key": key,
            "activo": symbol_by_key.get(key, key),
            "cantidad": float(qty),
            "coste_base_eur": _eur(cost),
            "coste_medio_eur": _eur(cost / qty) if qty else 0.0,
        })
    out.sort(key=lambda d: d["activo"])
    return out


def build_report(session: Session, year: int) -> TaxReport:
    events = load_events(session)
    fifo: FifoResult = run_fifo(events)
    report = TaxReport(year=year)

    details: dict[str, AssetDetail] = {}
    for row in fifo.disposals:
        if row.sold_at.year != year:
            continue
        if row.needs_price:
            report.rows_needing_price += 1
        if row.category == "spot":
            report.spot.add(row)
        elif row.category == "gift_sent":
            report.gifts_sent.add(row)
        elif row.category == "lost":
            report.lost_eur += row.cost_basis_eur
        elif row.category == "stolen":
            report.stolen_eur += row.cost_basis_eur
        if row.category in ("spot", "gift_sent"):
            d = details.setdefault(row.fifo_key,
                                   AssetDetail(row.fifo_key, row.symbol))
            d.rows.append(row)

    for inc in fifo.income:
        if inc.when.year != year:
            continue
        if inc.taxable:
            key = INCOME_LABELS.get(inc.tx_type, "otros_ingresos")
            report.income_taxable[key] = report.income_taxable.get(key, ZERO) + inc.value_eur
        else:
            report.income_nontaxable += inc.value_eur

    report.details = sorted(details.values(), key=lambda d: d.symbol)
    if report.rows_needing_price:
        report.warnings.append(
            f"{report.rows_needing_price} disposiciones sin precio EUR; "
            "valora manualmente para un informe exacto."
        )
    return report
