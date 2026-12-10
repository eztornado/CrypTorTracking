"""Build the Spanish tax report from stored ledger data.

FIFO runs across the *entire* history (lots carry across years); we then report
only the disposals and income that fall inside the requested fiscal year — the
same way CoinTracking's yearly report behaves.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from time import monotonic

from sqlalchemy import case, func, text
from sqlmodel import Session, select

from ..models import Asset, Direction, Movement, Transaction, TxType, Wallet
from .fifo import (
    DisposalRow,
    FifoResult,
    IncomeRow,
    LedgerEvent,
    RemovedRow,
    run_fifo,
)

ZERO = Decimal("0")
CENT = Decimal("0.01")


def _money(value: Decimal) -> Decimal:
    """Round a monetary amount to cents with tax-friendly half-up rounding."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _eur(value: Decimal) -> float:
    return float(_money(value))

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
    # Headline buckets: ONLY fully valued operations. This is deliberate: mixing
    # a missing price as if it were 0 € silently fabricates losses/gains.
    spot: GainBucket = field(default_factory=GainBucket)
    gifts_sent: GainBucket = field(default_factory=GainBucket)
    nfts: GainBucket = field(default_factory=GainBucket)
    # Best-effort bucket for operations with a missing price on either side.
    # Reported separately, never mixed into the headline total.
    provisional: GainBucket = field(default_factory=GainBucket)
    income_taxable: dict[str, Decimal] = field(default_factory=dict)
    income_nontaxable: Decimal = ZERO
    lost_eur: Decimal = ZERO
    stolen_eur: Decimal = ZERO
    details: list[AssetDetail] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rows_needing_price: int = 0
    internal_transfers_matched: int = 0
    hidden_dust: int = 0  # zero-value spam/dust assets omitted from the detail
    # Acquisitions (operations) that feed the reported disposals but lack an EUR
    # cost — complete these for an exact figure.
    unpriced_inputs: list[dict] = field(default_factory=list)
    untraced: list[dict] = field(default_factory=list)  # disposals with no acquisition on record
    # One entry per disposal that could not be fully valued (sale and/or cost).
    incomplete_disposals: list[dict] = field(default_factory=list)
    # Non-taxable outflows that consumed cost basis (withdrawals / DeFi exits).
    removed_withdrawals: list[dict] = field(default_factory=list)
    reconciliation: list[str] = field(default_factory=list)

    @property
    def capital_gains_total(self) -> Decimal:
        """Headline figure: complete operations only."""
        return self.spot.gain_eur + self.gifts_sent.gain_eur + self.nfts.gain_eur

    @property
    def complete_proceeds_eur(self) -> Decimal:
        """Sale value of complete operations (all capital-gains categories)."""
        return (
            self.spot.proceeds_eur
            + self.gifts_sent.proceeds_eur
            + self.nfts.proceeds_eur
        )

    @property
    def complete_cost_eur(self) -> Decimal:
        """Acquisition cost of complete operations."""
        return (
            self.spot.cost_eur
            + self.gifts_sent.cost_eur
            + self.nfts.cost_eur
        )

    @property
    def capital_gains_provisional(self) -> Decimal:
        """Best-effort figure if incomplete operations are included."""
        return self.capital_gains_total + self.provisional.gain_eur

    @property
    def income_taxable_total(self) -> Decimal:
        return sum(self.income_taxable.values(), ZERO)

    @property
    def has_incomplete(self) -> bool:
        return bool(self.incomplete_disposals) or self.rows_needing_price > 0


_CASILLAS_AYUDA = (
    "Las ganancias/pérdidas patrimoniales por transmisión de monedas virtuales "
    "tributan en la BASE IMPONIBLE DEL AHORRO (IRPF, Modelo 100). Se consignan en "
    "el apartado “Ganancias y pérdidas patrimoniales derivadas de la transmisión de "
    "monedas virtuales por particulares” (en la Renta 2023/2024, casillas del entorno "
    "1800–1814: tipo de moneda, fecha y valor de transmisión, fecha y valor de "
    "adquisición). Cada activo va en una entrada independiente. Los NFT y los "
    "márgenes/derivados/futuros tienen su propio bloque. Verifica la numeración exacta "
    "de casillas con el modelo del ejercicio vigente o con tu asesor: cambia cada año."
)


def declaration_guide(report: "TaxReport") -> dict:
    """Guía final para volcar el informe en la declaración de la renta (IRPF).

    Agrupa por activo (no se pueden volcar todos los registros): fecha más temprana
    de compra y más tardía de venta, precio medio, y suma de resultados — cuadrada
    con el total de ganancias patrimoniales.

    Only fully valued operations feed this guide. Incomplete ones are surfaced
    separately so the user knows the declaration figure is still provisional.
    """
    resumen = []
    suma = ZERO
    for d in report.details:
        rows = [r for r in d.rows if r.complete]
        if not rows:
            continue
        qty = sum((r.quantity for r in rows), ZERO)
        cost = sum((r.cost_basis_eur for r in rows), ZERO)
        proceeds = sum((r.proceeds_eur for r in rows), ZERO)
        gain = sum((r.gain_eur for r in rows), ZERO)
        buys = [r.acquired_at for r in rows if r.acquired_at]
        sells = [r.sold_at for r in rows]
        resumen.append({
            "activo": d.symbol,
            "fifo_key": d.fifo_key,
            "cantidad": float(qty),
            "primera_compra": min(buys).date().isoformat() if buys else None,
            "ultima_venta": max(sells).date().isoformat() if sells else None,
            "precio_medio_compra_eur": _eur(cost / qty) if qty else 0.0,
            "precio_medio_venta_eur": _eur(proceeds / qty) if qty else 0.0,
            "coste_total_eur": _eur(cost),
            "ingresos_total_eur": _eur(proceeds),
            "resultado_eur": _eur(gain),
        })
        suma += gain
    total = report.capital_gains_total
    return {
        "ganancias_patrimoniales": {
            "al_contado": _eur(report.spot.gain_eur),
            "regalos_enviados": _eur(report.gifts_sent.gain_eur),
            "nfts": _eur(report.nfts.gain_eur),
            "margenes_derivados_futuros": 0.0,
            "total_base_ahorro": _eur(total),
            # If some operations are still unvalued, this is the best-effort
            # figure and the report must be reviewed before filing.
            "total_provisional": _eur(report.capital_gains_provisional),
            "operaciones_incompletas": len(report.incomplete_disposals),
        },
        "resumen_por_activo": sorted(resumen, key=lambda x: (x["activo"], x["fifo_key"])),
        "cuadre_ok": abs(suma - total) < Decimal("0.005"),
        "casillas_ayuda": _CASILLAS_AYUDA,
    }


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
                "nfts": {
                    "precio_venta": _eur(report.nfts.proceeds_eur),
                    "coste_adquisicion": _eur(report.nfts.cost_eur),
                    "ganancia": _eur(report.nfts.gain_eur),
                },
                "margenes_derivados_futuros": 0.0,
                "total": _eur(report.capital_gains_total),
                "nota": (
                    "Introducir en la declaración de IRPF (base del ahorro). "
                    "Solo incluye operaciones completamente valoradas."
                ),
                "provisional": {
                    "precio_venta": _eur(
                        report.complete_proceeds_eur + report.provisional.proceeds_eur
                    ),
                    "coste_adquisicion": _eur(
                        report.complete_cost_eur + report.provisional.cost_eur
                    ),
                    "ganancia": _eur(report.capital_gains_provisional),
                    "operaciones_incompletas": len(report.incomplete_disposals),
                    "nota": (
                        "Estimación si se incluyen las operaciones sin valorar. "
                        "No usar para presentar sin revisar."
                    ),
                },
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
                        "wallet_compra": r.buy_wallet,
                        "origen_venta": r.sell_source,
                        "base_coste_eur": _eur(r.cost_basis_eur),
                        "ingresos_eur": _eur(r.proceeds_eur),
                        "beneficio_eur": _eur(r.gain_eur),
                        "categoria": r.category,
                        "sin_precio": r.needs_price,
                        "sin_precio_venta": r.proceeds_missing,
                        "sin_coste_adquisicion": r.cost_missing,
                        "completa": r.complete,
                    }
                    for r in d.rows
                ],
            }
            for d in report.details
        ],
        "avisos": report.warnings,
        "filas_sin_precio": report.rows_needing_price,
        "activos_dust_ocultados": report.hidden_dust,
        "transferencias_internas_emparejadas": report.internal_transfers_matched,
        "adquisiciones_sin_precio": report.unpriced_inputs,
        "disposiciones_sin_adquisicion": report.untraced,
        "operaciones_sin_valorar": report.incomplete_disposals,
        "salidas_sin_emparejar": report.removed_withdrawals,
        "reconciliacion": report.reconciliation,
        "metodologia": (
            "FIFO global por activo. Los totales principales solo incluyen "
            "operaciones con valor de venta y coste de adquisición conocidos; "
            "las incompletas se muestran aparte como estimación provisional."
        ),
        "guia_renta": declaration_guide(report),
    }


def load_events(session: Session) -> list[LedgerEvent]:
    """Flatten every Transaction+Movement into engine events."""
    rows = session.exec(
        select(Movement, Transaction, Asset)
        .join(Transaction, Movement.transaction_id == Transaction.id)
        .join(Asset, Movement.asset_id == Asset.id)
        .order_by(Transaction.datetime_utc, Transaction.id, Movement.id)
    ).all()
    events: list[LedgerEvent] = []
    for sequence, (mv, tx, asset) in enumerate(rows):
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
            wallet_id=tx.wallet_id,
            is_nft=asset.is_nft,
            tx_id=tx.id,
            sequence=sequence,
        ))
    return events


# Internal-transfer matching tolerances. Bridges and CEX withdrawals can take
# days, so the window is generous; amounts may shrink by a fee.
_XFER_WINDOW_S = 7 * 24 * 3600    # receive may land up to 7 days after the send
_XFER_SKEW_S = 3600               # tolerate ≤1h of receive-before-send (cross-chain clocks)
_XFER_MAX_LOSS = Decimal("0.05")  # ≤5% shrink (bridge/withdrawal fee) still matches


def match_internal_transfers(events: list[LedgerEvent]) -> int:
    """Mark deposit/withdrawal pairs between the user's OWN wallets as internal.

    Moving the same token between your wallets (directly, or bridged across
    chains via e.g. Portal) must NOT create a new acquisition lot, or holdings
    and cost basis get double-counted. We pair an outgoing WITHDRAWAL with a
    later incoming DEPOSIT of the same ticker, similar amount, on a different
    wallet, and neutralise both. Matching is by symbol so bridged tokens that
    keep their ticker across chains are caught too.
    """
    from collections import defaultdict

    sends_by_sym: dict[str, list[LedgerEvent]] = defaultdict(list)
    for e in events:
        if e.direction == Direction.OUT and e.tx_type == TxType.WITHDRAWAL \
                and not e.is_fiat and e.amount > 0:
            sends_by_sym[e.symbol.upper()].append(e)
    for lst in sends_by_sym.values():
        lst.sort(key=lambda e: e.when)

    used: set[int] = set()
    matched = 0
    receives = [
        e for e in events
        if e.direction == Direction.IN and e.tx_type == TxType.DEPOSIT
        and not e.is_fiat and e.amount > 0
    ]
    for r in sorted(receives, key=lambda e: e.when):
        best: LedgerEvent | None = None
        best_dt: float | None = None
        for s in sends_by_sym.get(r.symbol.upper(), []):
            if id(s) in used or s.wallet_id == r.wallet_id or s.amount <= 0:
                continue
            dt = (r.when - s.when).total_seconds()
            if dt < -_XFER_SKEW_S or dt > _XFER_WINDOW_S:   # send precedes receive
                continue
            shrink = (s.amount - r.amount) / s.amount
            if shrink < Decimal("-0.001") or shrink > _XFER_MAX_LOSS:
                continue
            if best is None or dt < best_dt:
                best, best_dt = s, dt
        if best is not None:
            best.is_internal = True
            r.is_internal = True
            used.add(id(best))
            matched += 1
    return matched


# Same-wallet round-trip tolerances. A bot/DEX that sends a token out and gets
# (almost) the same amount back within a short window is shuffling its OWN funds,
# not acquiring/disposing. Tight window + amount tolerance so a genuine
# "deposit, hold, withdraw later to sell" is never swept up.
_ROUNDTRIP_WINDOW_S = 6 * 3600
_ROUNDTRIP_SKEW_S = 300            # receive may precede send by ≤5 min (clock skew)
_ROUNDTRIP_TOL = Decimal("0.01")   # ≤1% amount difference still counts as the same coins


def match_internal_roundtrips(events: list[LedgerEvent]) -> int:
    """Neutralise WITHDRAWAL→DEPOSIT round-trips of the same token within the SAME
    wallet (DEX/pool interactions, market-making bots).

    Without this, every re-deposit creates a fresh cost lot at the market price of
    that instant while the matching withdrawal removes an older lot with no gain —
    so churning your own coins silently *resets* their cost basis. Pairing the two
    legs and marking both internal keeps the original acquisition cost intact. This
    never changes disposal proceeds (sales are untouched), only the cost basis that
    flows to later real disposals.
    """
    deps: dict[tuple, list[LedgerEvent]] = defaultdict(list)
    wds: dict[tuple, list[LedgerEvent]] = defaultdict(list)
    for e in events:
        if e.is_fiat or e.is_internal or e.amount <= 0:
            continue
        key = (e.wallet_id, e.symbol.upper())
        if e.direction == Direction.IN and e.tx_type == TxType.DEPOSIT:
            deps[key].append(e)
        elif e.direction == Direction.OUT and e.tx_type == TxType.WITHDRAWAL:
            wds[key].append(e)

    matched = 0
    for key, dep_list in deps.items():
        send_list = wds.get(key)
        if not send_list:
            continue
        send_list = sorted(send_list, key=lambda e: e.when)
        used: set[int] = set()
        for d in sorted(dep_list, key=lambda e: e.when):
            best: LedgerEvent | None = None
            best_dt: float | None = None
            for w in send_list:
                if id(w) in used or w.amount <= 0:
                    continue
                # The re-deposit must come AFTER the withdrawal. Using abs()
                # here matched an old deposit with a later withdrawal and then
                # created a brand-new zero-cost lot from the real re-deposit.
                dt = (d.when - w.when).total_seconds()
                if dt < -_ROUNDTRIP_SKEW_S or dt > _ROUNDTRIP_WINDOW_S:
                    continue
                if abs(d.amount - w.amount) / w.amount > _ROUNDTRIP_TOL:
                    continue
                if best is None or dt < best_dt:
                    best, best_dt = w, dt
            if best is not None:
                d.is_internal = True
                best.is_internal = True
                used.add(id(best))
                matched += 1
    return matched


_BALANCE_CACHE: dict[tuple, dict] = {}
_BALANCE_CACHE_MAX = 16
_FP_MEMO: dict[object, tuple[tuple, float, int]] = {}
_FP_TTL_S = 2.0


def _sqlite_data_version(session: Session) -> int:
    """Cheap signal that another connection committed to the SQLite file."""
    try:
        value = session.exec(text("PRAGMA data_version")).scalar()
        return int(value or 0)
    except Exception:
        # Non-SQLite backends: fall back to the TTL-only behaviour.
        return 0


def clear_balance_cache() -> None:
    """Drop cached balances and the fingerprint memo after a write."""
    _BALANCE_CACHE.clear()
    _FP_MEMO.clear()


def _balance_fingerprint(session: Session) -> tuple:
    """Cheap data version for the balances cache.

    It changes when rows are added/removed, an EUR value is edited, a movement
    direction changes, or an asset's fiat/NFT flag changes. Transaction types
    and asset pool keys are assumed immutable through the API; if they are
    edited directly in SQLite, restart the process (or call
    ``clear_balance_cache()``).
    """
    movements = session.exec(select(
        func.count(Movement.id),
        func.coalesce(func.max(Movement.id), 0),
        func.coalesce(func.sum(Movement.amount), 0),
        func.coalesce(func.sum(Movement.value_eur), 0),
        func.coalesce(func.sum(case(
            (Movement.direction == Direction.IN, 1), else_=0
        )), 0),
        func.coalesce(func.sum(case(
            (Movement.direction == Direction.OUT, 1), else_=0
        )), 0),
        func.coalesce(func.sum(case(
            (Movement.direction == Direction.FEE, 1), else_=0
        )), 0),
    )).one()
    transactions = session.exec(select(
        func.count(Transaction.id),
        func.coalesce(func.max(Transaction.id), 0),
    )).one()
    assets = session.exec(select(
        func.count(Asset.id),
        func.coalesce(func.sum(func.length(Asset.fifo_key)), 0),
        func.coalesce(func.sum(func.length(Asset.symbol)), 0),
        func.coalesce(func.sum(case((Asset.is_fiat == True, 1), else_=0)), 0),  # noqa: E712
        func.coalesce(func.sum(case((Asset.is_nft == True, 1), else_=0)), 0),  # noqa: E712
    )).one()
    return tuple(movements) + tuple(transactions) + tuple(assets)


def _cached_balance_fingerprint(session: Session) -> tuple:
    """Avoid three full-table aggregates on every read.

    Reuses the last fingerprint for at most ``_FP_TTL_S`` seconds, but forces a
    recompute as soon as another SQLite connection commits (``PRAGMA
    data_version`` changes). App-level writes are covered by the commit hook in
    ``cache_hooks.py`` (plus explicit ``clear_balance_cache`` calls), so a
    same-connection write is never served stale.
    """
    bind = session.get_bind()
    now = monotonic()
    data_version = _sqlite_data_version(session)
    memo = _FP_MEMO.get(bind)
    if (
        memo is not None
        and now - memo[1] <= _FP_TTL_S
        and memo[2] == data_version
    ):
        return memo[0]
    fingerprint = _balance_fingerprint(session)
    _FP_MEMO[bind] = (fingerprint, now, data_version)
    return fingerprint


def build_balances(session: Session, year: int | None = None) -> dict:
    """Per-asset holdings at the end of ``year`` with FIFO remaining cost basis.

    Quantity is the signed LEDGER sum (every IN minus every OUT/FEE) per asset:
    that is the real balance, and internal transfers between own wallets cancel
    out automatically. Cost basis, however, must come from the FIFO *open lots*
    (the oldest lots are sold first). Using an average acquisition price — as the
    previous implementation did — overstates the remaining cost after a partial
    sale and is not the Spanish FIFO method.

    The two views are reconciled and any mismatch is surfaced as a warning:
    negative balances, quantities without a FIFO lot, FIFO lots without ledger
    quantity (e.g. an unrecorded bridge fee), or lots missing a price.
    """
    cache_key = (session.get_bind(), year, _cached_balance_fingerprint(session))
    cached = _BALANCE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    events = load_events(session)
    if year is not None:
        events = [e for e in events if e.when.year <= year]
    match_internal_transfers(events)
    match_internal_roundtrips(events)
    fifo = run_fifo(events)

    DUST = Decimal("0.000001")
    ledger: dict[str, dict] = {}
    for e in events:
        if e.is_fiat:
            continue
        a = ledger.setdefault(e.fifo_key, {"symbol": e.symbol, "qty": ZERO})
        a["symbol"] = e.symbol
        if e.direction == Direction.IN:
            a["qty"] += e.amount
        else:  # OUT or FEE leave the wallet
            a["qty"] -= e.amount

    fifo_qty: dict[str, Decimal] = defaultdict(lambda: ZERO)
    fifo_cost: dict[str, Decimal] = defaultdict(lambda: ZERO)
    fifo_costed_qty: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for key, lots in fifo.open_lots.items():
        for lot in lots:
            fifo_qty[key] += lot.remaining
            if not lot.missing_cost:
                fifo_cost[key] += lot.remaining * lot.cost_per_unit
                fifo_costed_qty[key] += lot.remaining

    warnings: list[str] = []
    out: list[dict] = []
    total_cost = ZERO

    for key in sorted(set(ledger) | set(fifo_qty)):
        a = ledger.get(key, {"symbol": key, "qty": ZERO})
        qty = a["qty"]
        symbol = a["symbol"]
        if qty < -DUST:
            warnings.append(
                f"{symbol}: saldo negativo ({qty}). Revisa duplicados o salidas sin entrada."
            )
            continue
        if qty <= DUST:
            continue

        fq = fifo_qty.get(key, ZERO)
        fcost = fifo_cost.get(key, ZERO)
        fcosted = fifo_costed_qty.get(key, ZERO)
        if fq > 0:
            covered_qty = min(fq, qty)
            # If FIFO holds more than the ledger (e.g. an unrecorded bridge fee),
            # scale both cost and costed quantity down to the real quantity.
            ratio = covered_qty / fq
            cost = fcost * ratio
            costed_qty = fcosted * ratio
        else:
            covered_qty = ZERO
            cost = ZERO
            costed_qty = ZERO

        if fq < qty - DUST:
            warnings.append(
                f"{symbol}: {qty - fq} unidades sin lote FIFO (¿transferencia interna "
                "no emparejada o histórico incompleto?). El coste mostrado es parcial."
            )
        elif fq > qty + DUST:
            warnings.append(
                f"{symbol}: FIFO tiene {fq} unidades pero el libro {qty}; "
                "posible fee de puente/retirada no registrado. Coste prorrateado."
            )
        if costed_qty < covered_qty - DUST:
            warnings.append(
                f"{symbol}: parte del coste de adquisición no está valorada; "
                "completa los precios para un coste base exacto."
            )

        avg = (cost / costed_qty) if costed_qty > 0 else ZERO
        coverage = float(costed_qty / qty) if qty else 0.0
        out.append({
            "fifo_key": key,
            "activo": symbol,
            "cantidad": float(qty),
            "coste_medio_eur": _eur(avg),
            "coste_base_eur": _eur(cost),
            # Both names are exposed: ``cobertura_coste`` is the accurate one,
            # ``cobertura_precio`` stays for older frontends.
            "cobertura_coste": round(coverage, 2),
            "cobertura_precio": round(coverage, 2),
        })
        total_cost += cost

    out.sort(key=lambda d: -d["coste_base_eur"])
    data = {
        "holdings": out,
        "warnings": warnings,
        "total_coste_base_eur": _eur(total_cost),
        "num_activos": len(out),
    }
    if len(_BALANCE_CACHE) >= _BALANCE_CACHE_MAX:
        _BALANCE_CACHE.clear()
        _FP_MEMO.clear()
    _BALANCE_CACHE[cache_key] = data
    return data


def _wallet_by_movement(session: Session, ids: set[int]) -> dict[int, str]:
    """Map acquisition movement id -> wallet label."""
    if not ids:
        return {}
    rows = session.exec(
        select(Movement.id, Wallet.label)
        .join(Transaction, Movement.transaction_id == Transaction.id)
        .join(Wallet, Transaction.wallet_id == Wallet.id)
        .where(Movement.id.in_(ids))
    ).all()
    return {mid: label for mid, label in rows}


def _describe_movements(session: Session, ids: set[int]) -> list[dict]:
    """Turn acquisition movement ids into editable operation descriptions."""
    if not ids:
        return []
    rows = session.exec(
        select(Movement, Transaction, Asset)
        .join(Transaction, Movement.transaction_id == Transaction.id)
        .join(Asset, Movement.asset_id == Asset.id)
        .where(Movement.id.in_(ids))
    ).all()
    wallet_labels = dict(session.exec(select(Wallet.id, Wallet.label)).all())
    out = []
    for mv, tx, a in rows:
        out.append({
            "movimiento_id": mv.id,
            "activo": a.symbol,
            "cantidad": float(mv.amount),
            "fecha": tx.datetime_utc.date().isoformat(),
            "origen": tx.source,
            "wallet": wallet_labels.get(tx.wallet_id),
            "tipo": tx.type.value,
            "tx_hash": tx.tx_hash,
        })
    out.sort(key=lambda d: (d["activo"], d["fecha"]))
    return out


def _incomplete_dict(row: DisposalRow) -> dict:
    motivos = []
    if row.proceeds_missing:
        motivos.append("sin_precio_venta")
    if row.cost_missing:
        motivos.append("sin_coste_adquisicion")
    return {
        "activo": row.symbol,
        "fifo_key": row.fifo_key,
        "cantidad": float(row.quantity),
        "fecha_adquisicion": row.acquired_at.date().isoformat() if row.acquired_at else None,
        "fecha_venta": row.sold_at.date().isoformat(),
        "motivo": "+".join(motivos) or "desconocido",
        "base_coste_eur": _eur(row.cost_basis_eur),
        "ingresos_eur": _eur(row.proceeds_eur),
        "beneficio_provisional_eur": _eur(row.gain_eur),
        "movimiento_compra_id": row.buy_movement_id,
        "movimiento_venta_id": row.sell_movement_id,
        "wallet_venta_id": row.sell_wallet_id,
    }


def _register_disposal(
    report: TaxReport,
    row: DisposalRow,
    details: dict[str, AssetDetail],
    unpriced_ids: set[int],
    untraced: dict[str, Decimal],
) -> None:
    """Route one FIFO disposal to the right bucket, keeping incomplete rows out
    of the headline totals but visible in the detail and the provisional bucket."""
    if row.proceeds_missing or row.cost_missing:
        report.rows_needing_price += 1
        if row.category in ("spot", "gift_sent", "nft"):
            report.provisional.add(row)
        report.incomplete_disposals.append(_incomplete_dict(row))
        if row.cost_missing:
            if row.buy_movement_id is not None:
                unpriced_ids.add(row.buy_movement_id)
            else:
                untraced[row.symbol] += row.quantity
    else:
        if row.category == "spot":
            report.spot.add(row)
        elif row.category == "gift_sent":
            report.gifts_sent.add(row)
        elif row.category == "lost":
            report.lost_eur += row.cost_basis_eur
        elif row.category == "stolen":
            report.stolen_eur += row.cost_basis_eur
        elif row.category == "nft":
            report.nfts.add(row)

    if row.category in ("spot", "gift_sent", "nft"):
        d = details.setdefault(row.fifo_key, AssetDetail(row.fifo_key, row.symbol))
        d.rows.append(row)


def _add_removal_warnings(
    report: TaxReport,
    fifo: FifoResult,
    wallet_id: int | None = None,
    year: int | None = None,
    until: datetime | None = None,
) -> None:
    removed = [
        r for r in fifo.removed
        if (wallet_id is None or r.wallet_id == wallet_id)
        and (year is None or r.when.year == year)
        and (until is None or r.when <= until)
    ]
    if not removed:
        return
    report.removed_withdrawals = [
        {
            "activo": r.symbol,
            "fifo_key": r.fifo_key,
            "cantidad": float(r.quantity),
            "cantidad_sin_lote": float(r.uncovered_quantity),
            "fecha": r.when.date().isoformat(),
            "coste_base_eur": _eur(r.cost_basis_eur),
            "origen": r.source,
            "movimiento_id": r.movement_id,
            "wallet_id": r.wallet_id,
        }
        for r in removed
    ]
    total_cost = sum((r.cost_basis_eur for r in removed), ZERO)
    report.warnings.append(
        f"{len(removed)} salidas no fiscales (retiradas/salidas DeFi) consumieron "
        f"{_eur(total_cost)} EUR de coste base. Si alguna era una venta o un regalo, "
        "reclasifícala para que tribute."
    )
    unmatched = [r for r in removed if r.uncovered_quantity > 0]
    if unmatched:
        total_uncovered = sum((r.uncovered_quantity for r in unmatched), ZERO)
        report.warnings.append(
            f"{len(unmatched)} salidas no tenían lote de origen ({total_uncovered} "
            "unidades): el coste base es desconocido, no 0. Revisa el histórico."
        )


def _add_incomplete_warnings(report: TaxReport) -> None:
    if report.incomplete_disposals:
        report.warnings.append(
            f"{len(report.incomplete_disposals)} operaciones sin valorar quedan fuera "
            "del total principal. La estimación provisional es "
            f"{_eur(report.capital_gains_provisional)} EUR; complétalas para presentar."
        )
    if report.unpriced_inputs:
        report.warnings.append(
            f"{len(report.unpriced_inputs)} adquisiciones que alimentan estas ventas "
            "no tienen precio EUR. Complétalas para una cifra exacta."
        )
    if report.untraced:
        report.warnings.append(
            "Algunas ventas no tienen adquisición trazable (posible actividad previa "
            "a la residencia o falta una wallet): su coste base es desconocido, no 0."
        )


def build_traced_report(
    session: Session, wallet_id: int, year: int | None = None
) -> TaxReport:
    """Most-exact FIFO for ONE wallet's disposals: runs GLOBAL FIFO (so cost basis
    traces to the real acquisition via internal-transfer matching), then reports
    only disposals that settled in ``wallet_id``. Lists the unpriced acquisitions
    feeding those disposals so they can be fixed.
    """
    events = load_events(session)
    internal = match_internal_transfers(events)
    match_internal_roundtrips(events)
    fifo: FifoResult = run_fifo(events)
    report = TaxReport(year=year or 0)
    report.internal_transfers_matched = internal

    details: dict[str, AssetDetail] = {}
    unpriced_ids: set[int] = set()
    untraced: dict[str, Decimal] = defaultdict(lambda: ZERO)

    for row in fifo.disposals:
        if row.sell_wallet_id != wallet_id:
            continue
        if year is not None and row.sold_at.year != year:
            continue
        _register_disposal(report, row, details, unpriced_ids, untraced)

    # Resolve the acquisition wallet label for each detail row.
    all_rows = [r for d in details.values() for r in d.rows]
    buy_ids = {r.buy_movement_id for r in all_rows if r.buy_movement_id is not None}
    wallet_by_mv = _wallet_by_movement(session, buy_ids)
    for r in all_rows:
        r.buy_wallet = wallet_by_mv.get(r.buy_movement_id)

    report.details, report.hidden_dust = _drop_zero_sum(details.values())
    report.unpriced_inputs = _describe_movements(session, unpriced_ids)
    report.untraced = [
        {"activo": k, "cantidad_sin_origen": float(v)} for k, v in sorted(untraced.items())
    ]
    _add_removal_warnings(report, fifo, wallet_id=wallet_id, year=year)
    _add_incomplete_warnings(report)
    return report


_STABLE = {"USDC", "USDT", "DAI", "BUSD", "FDUSD", "USDE"}


def build_lineage(session: Session, wallet_id: int, year: int | None = None) -> dict:
    """Trace, via FIFO, every permuta (swap) that fed the assets sold in
    ``wallet_id`` (optionally limited to disposals in ``year``), back to their
    value origin (stablecoin/fiat/deposit).

    Walks the FIFO consumption graph backwards: each sale -> its acquisition lots
    -> the swap that produced them -> what was spent -> recurse, stopping when the
    spent asset is a stablecoin/fiat (the EUR-equivalent origin) or a deposit.
    """
    events = load_events(session)
    match_internal_transfers(events)
    match_internal_roundtrips(events)
    fifo = run_fifo(events)

    sell_to_buys: dict[int, set[int]] = defaultdict(set)
    for r in fifo.disposals:
        if r.sell_movement_id and r.buy_movement_id:
            sell_to_buys[r.sell_movement_id].add(r.buy_movement_id)

    rows = session.exec(
        select(Movement, Transaction, Asset)
        .join(Transaction, Movement.transaction_id == Transaction.id)
        .join(Asset, Movement.asset_id == Asset.id)
    ).all()
    wallet_labels = dict(session.exec(select(Wallet.id, Wallet.label)).all())
    mv_info: dict[int, dict] = {}
    tx_legs: dict[int, list[int]] = defaultdict(list)
    for mv, tx, a in rows:
        mv_info[mv.id] = {
            "tx_id": tx.id, "symbol": a.symbol, "direction": mv.direction.value,
            "amount": mv.amount, "value_eur": mv.value_eur, "when": tx.datetime_utc,
            "wallet": wallet_labels.get(tx.wallet_id), "source": tx.source,
            "type": tx.type.value, "tx_hash": tx.tx_hash,
            "is_fiat": a.is_fiat, "is_stable": a.symbol.upper() in _STABLE,
        }
        tx_legs[tx.id].append(mv.id)

    seeds = [
        r.sell_movement_id for r in fifo.disposals
        if r.sell_wallet_id == wallet_id and r.sell_movement_id and r.category == "spot"
        and (year is None or r.sold_at.year == year)
    ]
    related_tx: set[int] = set()
    visited: set[int] = set()
    frontier = list(seeds)
    # include the Binance sale transactions themselves
    for mv_id in seeds:
        if mv_id in mv_info:
            related_tx.add(mv_info[mv_id]["tx_id"])

    _CAP = 4000  # safety cap so a fungible (USDC) chain can't explode unbounded
    capped = False
    while frontier and not capped:
        sell_mv = frontier.pop()
        if sell_mv in visited:
            continue
        visited.add(sell_mv)
        for buy_mv in sell_to_buys.get(sell_mv, ()):
            info = mv_info.get(buy_mv)
            if not info:
                continue
            tx_id = info["tx_id"]
            related_tx.add(tx_id)
            if len(related_tx) >= _CAP:
                capped = True
                break
            for leg_mv in tx_legs.get(tx_id, ()):
                leg = mv_info[leg_mv]
                # Trace what was spent back to its true value origin; stop only at
                # fiat (EUR) — stablecoins are followed (you may have got the USDC
                # by selling something), deposits/income are natural origins.
                if leg["direction"] == "out" and not leg["is_fiat"]:
                    frontier.append(leg_mv)

    permutas = []
    for tx_id in related_tx:
        legs = [mv_info[m] for m in tx_legs.get(tx_id, [])]
        if not legs:
            continue
        when = legs[0]["when"]
        permutas.append({
            "fecha": when.isoformat(),
            "tipo": legs[0]["type"],
            "origen": legs[0]["source"],
            "wallet": legs[0]["wallet"],
            "tx_hash": legs[0]["tx_hash"],
            "entradas": [
                {"activo": l["symbol"], "cantidad": float(l["amount"]),
                 "valor_eur": _eur(l["value_eur"]) if l["value_eur"] is not None else None}
                for l in legs if l["direction"] == "in"
            ],
            "salidas": [
                {"activo": l["symbol"], "cantidad": float(l["amount"]),
                 "valor_eur": _eur(l["value_eur"]) if l["value_eur"] is not None else None}
                for l in legs if l["direction"] in ("out", "fee")
            ],
        })
    permutas.sort(key=lambda p: p["fecha"])

    # --- CoinTracking-style view: one row per FIFO disposal in the chain, grouped
    #     by asset, with a per-asset subtotal (matches the 1.1.1 detail tables). ---
    def _moneda_compra(buy_mv: int | None) -> str:
        """Currency spent to acquire the lot = the OUT leg of its buy transaction."""
        if buy_mv is None:
            return ""
        info = mv_info.get(buy_mv)
        if not info:
            return ""
        for leg_mv in tx_legs.get(info["tx_id"], ()):
            leg = mv_info[leg_mv]
            if leg["direction"] in ("out", "fee") and leg["amount"] > 0:
                return leg["symbol"]
        return ""

    def _categoria(sell_mv: int | None) -> str:
        info = mv_info.get(sell_mv) if sell_mv else None
        if info:
            for leg_mv in tx_legs.get(info["tx_id"], ()):
                leg = mv_info[leg_mv]
                if leg["direction"] == "in" and leg["is_fiat"]:
                    return "Cripto → Fiat"
        return "Cripto → Cripto"

    grouped: dict[str, dict] = {}
    for r in fifo.disposals:
        if r.sell_movement_id not in visited or r.category != "spot":
            continue
        info = mv_info.get(r.buy_movement_id) if r.buy_movement_id else None
        g = grouped.setdefault(r.fifo_key, {
            "activo": r.symbol, "filas": [],
            "_c": ZERO, "_i": ZERO, "_b": ZERO,
        })
        g["filas"].append({
            "cantidad": float(r.quantity),
            "fecha_adquisicion": r.acquired_at.isoformat() if r.acquired_at else None,
            "fecha_venta": r.sold_at.isoformat(),
            "compra_entrada": (info["wallet"] if info else None) or r.buy_source or "—",
            "moneda_compra": _moneda_compra(r.buy_movement_id),
            "categoria": _categoria(r.sell_movement_id),
            "tipo": "Operación",
            "base_coste_eur": _eur(r.cost_basis_eur),
            "ingresos_eur": _eur(r.proceeds_eur),
            "beneficio_eur": _eur(r.gain_eur),
            "sin_precio": r.needs_price,
        })
        g["_c"] += r.cost_basis_eur
        g["_i"] += r.proceeds_eur
        g["_b"] += r.gain_eur

    disposiciones_por_activo = []
    for key in sorted(grouped, key=lambda k: grouped[k]["activo"].upper()):
        g = grouped[key]
        g["filas"].sort(key=lambda f: (f["fecha_venta"], f["fecha_adquisicion"] or ""))
        disposiciones_por_activo.append({
            "activo": g["activo"],
            "fifo_key": key,
            "filas": g["filas"],
            "suma": {
                "base_coste_eur": _eur(g["_c"]),
                "ingresos_eur": _eur(g["_i"]),
                "beneficio_eur": _eur(g["_b"]),
            },
        })

    return {
        "wallet_id": wallet_id,
        "year": year,
        "num_permutas": len(permutas),
        "permutas": permutas,
        "disposiciones_por_activo": disposiciones_por_activo,
    }


def build_report(
    session: Session, year: int | None = None, source: str | None = None,
    until: "datetime | None" = None,
) -> TaxReport:
    """FIFO capital-gains report.

    ``year``   None = every year combined.
    ``source`` None = all wallets/exchanges; e.g. "binance" restricts the FIFO to
               just that ledger (deposits valued at historical market price).
    ``until``  only report disposals on/before this instant (residency cutoff).
               FIFO still runs over the full history so cost basis is intact.
    """
    events = load_events(session)
    if source:
        events = [e for e in events if e.source == source]
    internal = match_internal_transfers(events)
    match_internal_roundtrips(events)
    fifo: FifoResult = run_fifo(events)
    report = TaxReport(year=year or 0)
    report.internal_transfers_matched = internal

    details: dict[str, AssetDetail] = {}
    unpriced_ids: set[int] = set()
    untraced: dict[str, Decimal] = defaultdict(lambda: ZERO)

    for row in fifo.disposals:
        if year is not None and row.sold_at.year != year:
            continue
        if until is not None and row.sold_at > until:
            continue
        _register_disposal(report, row, details, unpriced_ids, untraced)

    for inc in fifo.income:
        if year is not None and inc.when.year != year:
            continue
        if until is not None and inc.when > until:
            continue
        if inc.taxable:
            key = INCOME_LABELS.get(inc.tx_type, "otros_ingresos")
            report.income_taxable[key] = report.income_taxable.get(key, ZERO) + inc.value_eur
        else:
            report.income_nontaxable += inc.value_eur

    report.details, report.hidden_dust = _drop_zero_sum(details.values())
    report.unpriced_inputs = _describe_movements(session, unpriced_ids)
    report.untraced = [
        {"activo": k, "cantidad_sin_origen": float(v)} for k, v in sorted(untraced.items())
    ]
    _add_removal_warnings(report, fifo, year=year, until=until)
    _add_incomplete_warnings(report)
    return report


def _drop_zero_sum(details) -> tuple[list, int]:
    """Hide assets whose cost AND proceeds round to 0 EUR (spam/dust received with
    no value) to keep the report readable. Totals are unaffected (they add 0).

    Never hide an asset with incomplete operations: the user must be able to see
    what is still missing.
    """
    kept, hidden = [], 0
    for d in details:
        incomplete = any(r.needs_price for r in d.rows)
        if not incomplete and _money(d.cost_eur) == 0 and _money(d.proceeds_eur) == 0:
            hidden += 1
        else:
            kept.append(d)
    kept.sort(key=lambda d: (d.symbol, d.fifo_key))
    return kept, hidden
