"""Global FIFO engine for Spanish crypto taxation.

Spain requires FIFO for homogeneous assets, and a crypto<->crypto swap is a
disposal (*permuta*) valued at market price in EUR. This engine pools every unit
of an asset (by ``fifo_key``) into one chronological queue and matches each
disposal against the oldest lots first, producing per-disposal rows that mirror
CoinTracking's detail tables.

The engine is pure: it consumes plain ``LedgerEvent`` records and returns
results, so it is trivially unit-testable and independent of the ORM/HTTP layers.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from ..models import Direction, TxType

ZERO = Decimal("0")

# --- classification ------------------------------------------------------- #
# Acquisitions that ALSO count as taxable general income (report section 2).
INCOME_TYPES = {
    TxType.STAKING, TxType.LIQUIDITY_REWARD, TxType.AIRDROP, TxType.INTEREST,
    TxType.LENDING, TxType.DIVIDEND, TxType.REWARD, TxType.MASTERNODE,
    TxType.MINING, TxType.INCOME,
}
NONTAXABLE_INCOME_TYPES = {TxType.AIRDROP_NONTAXABLE, TxType.INCOME_NONTAXABLE}
# Pure acquisitions (create a cost lot, no income).
ACQUIRE_ONLY_TYPES = {TxType.DEPOSIT, TxType.GIFT_IN, TxType.MINTING,
                      TxType.MINING_COMMERCIAL}
# Disposals (consume lots, realise gain/loss).
DISPOSAL_TYPES = {TxType.SPEND, TxType.GIFT_OUT, TxType.LOST, TxType.STOLEN}
# Movements that never touch the FIFO queue.
NEUTRAL_TYPES = {TxType.TRANSFER}
# Outflows that REMOVE lots from the pool without realising a taxable gain
# (LP deposits, sends to contracts/external). Leaving these neutral lets lots
# pile up (LP round-trips double-counted), wildly inflating cost basis.
REMOVE_TYPES = {TxType.WITHDRAWAL}

# Report category for a disposal, by transaction type.
DISPOSAL_CATEGORY = {
    TxType.TRADE: "spot",
    TxType.SPEND: "spot",
    TxType.FEE: "spot",
    TxType.GIFT_OUT: "gift_sent",
    TxType.LOST: "lost",
    TxType.STOLEN: "stolen",
}


@dataclass
class LedgerEvent:
    """A single asset leg, flattened from Transaction+Movement for the engine."""
    when: datetime
    tx_type: TxType
    direction: Direction
    fifo_key: str
    symbol: str
    amount: Decimal                 # always positive
    value_eur: Decimal | None       # EUR valuation of the leg (None = unknown)
    source: str = ""
    is_fiat: bool = False
    movement_id: int | None = None
    wallet_id: int | None = None
    is_internal: bool = False        # matched transfer between the user's own wallets
    is_nft: bool = False


@dataclass
class DisposalRow:
    fifo_key: str
    symbol: str
    quantity: Decimal
    acquired_at: datetime | None
    sold_at: datetime
    buy_source: str
    sell_source: str
    cost_basis_eur: Decimal
    proceeds_eur: Decimal
    gain_eur: Decimal
    category: str                   # spot / gift_sent / lost / stolen
    needs_price: bool = False       # valuation was missing somewhere
    buy_movement_id: int | None = None   # acquisition lot feeding this disposal
    sell_movement_id: int | None = None  # the disposal's own movement
    sell_wallet_id: int | None = None    # wallet where the disposal settled
    cost_missing: bool = False           # the consumed lot had no EUR cost basis
    buy_wallet: str | None = None        # acquisition wallet label (filled in service)


@dataclass
class IncomeRow:
    fifo_key: str
    symbol: str
    when: datetime
    tx_type: TxType
    amount: Decimal
    value_eur: Decimal
    taxable: bool


@dataclass
class _Lot:
    remaining: Decimal
    cost_per_unit: Decimal
    acquired_at: datetime
    source: str
    missing_cost: bool
    movement_id: int | None = None


@dataclass
class FifoResult:
    disposals: list[DisposalRow] = field(default_factory=list)
    income: list[IncomeRow] = field(default_factory=list)
    # Remaining open lots per asset at the end (for unrealised holdings).
    open_lots: dict[str, list[_Lot]] = field(default_factory=dict)


def _classify_direction(ev: LedgerEvent) -> str:
    """Return one of: acquire, dispose, neutral — for this specific leg."""
    if ev.is_fiat:
        return "neutral"
    if ev.is_internal:
        return "neutral"          # transfer between own wallets: no lot, no disposal
    if ev.tx_type in NEUTRAL_TYPES:
        return "neutral"
    if ev.direction == Direction.IN:
        if ev.tx_type in (TxType.TRADE,) or ev.tx_type in INCOME_TYPES \
                or ev.tx_type in NONTAXABLE_INCOME_TYPES \
                or ev.tx_type in ACQUIRE_ONLY_TYPES:
            return "acquire"
        return "neutral"
    # OUT or FEE
    if ev.tx_type == TxType.TRADE or ev.tx_type == TxType.FEE \
            or ev.tx_type in DISPOSAL_TYPES:
        return "dispose"
    if ev.tx_type in REMOVE_TYPES:
        return "remove"
    return "neutral"


def _event_sort_key(ev: LedgerEvent):
    # Same instant: process acquisitions before disposals so a same-moment buy
    # can cover a sell (matches exchange convert semantics).
    role = 0 if _classify_direction(ev) == "acquire" else 1
    return (ev.when, role)


def run_fifo(events: list[LedgerEvent]) -> FifoResult:
    result = FifoResult()
    queues: dict[str, deque[_Lot]] = defaultdict(deque)

    for ev in sorted(events, key=_event_sort_key):
        role = _classify_direction(ev)

        # Income recognition happens regardless of the FIFO bookkeeping.
        if ev.direction == Direction.IN and ev.tx_type in (
            INCOME_TYPES | NONTAXABLE_INCOME_TYPES
        ):
            result.income.append(IncomeRow(
                fifo_key=ev.fifo_key, symbol=ev.symbol, when=ev.when,
                tx_type=ev.tx_type, amount=ev.amount,
                value_eur=ev.value_eur or ZERO,
                taxable=ev.tx_type in INCOME_TYPES,
            ))

        if role == "acquire":
            missing = ev.value_eur is None
            cost_per_unit = (ev.value_eur / ev.amount) if (not missing and ev.amount) else ZERO
            queues[ev.fifo_key].append(_Lot(
                remaining=ev.amount, cost_per_unit=cost_per_unit,
                acquired_at=ev.when, source=ev.source, missing_cost=missing,
                movement_id=ev.movement_id,
            ))
        elif role == "dispose":
            _consume(ev, queues[ev.fifo_key], result)
        elif role == "remove":
            _consume(ev, queues[ev.fifo_key], result, record=False)

    result.open_lots = {k: list(q) for k, q in queues.items() if q}
    return result


def _consume(ev: LedgerEvent, queue: deque[_Lot], result: FifoResult,
             record: bool = True) -> None:
    """Consume ``ev.amount`` from the queue (FIFO). ``record=False`` removes the
    quantity without emitting a taxable disposal — for outflows that leave the
    pool but aren't sales (LP deposits, transfers to contracts/external)."""
    qty_left = ev.amount
    proceeds_per_unit = (ev.value_eur / ev.amount) if (ev.value_eur is not None and ev.amount) else None
    category = "nft" if ev.is_nft else DISPOSAL_CATEGORY.get(ev.tx_type, "spot")

    while qty_left > 0:
        if not queue:
            if not record:
                break  # removing coins with no lot on record: nothing to do
            # No acquisition on record -> phantom lot with zero basis (flagged).
            take = qty_left
            cost = ZERO
            proceeds = (proceeds_per_unit * take) if proceeds_per_unit is not None else ZERO
            result.disposals.append(DisposalRow(
                fifo_key=ev.fifo_key, symbol=ev.symbol, quantity=take,
                acquired_at=None, sold_at=ev.when, buy_source="(desconocido)",
                sell_source=ev.source, cost_basis_eur=cost, proceeds_eur=proceeds,
                gain_eur=proceeds - cost, category=category,
                needs_price=proceeds_per_unit is None, cost_missing=True,
                sell_movement_id=ev.movement_id, sell_wallet_id=ev.wallet_id,
            ))
            qty_left = ZERO
            break

        lot = queue[0]
        take = min(qty_left, lot.remaining)
        cost = take * lot.cost_per_unit
        proceeds = (proceeds_per_unit * take) if proceeds_per_unit is not None else ZERO
        if record:
            result.disposals.append(DisposalRow(
                fifo_key=ev.fifo_key, symbol=ev.symbol, quantity=take,
                acquired_at=lot.acquired_at, sold_at=ev.when, buy_source=lot.source,
                sell_source=ev.source, cost_basis_eur=cost, proceeds_eur=proceeds,
                gain_eur=proceeds - cost, category=category,
                needs_price=(proceeds_per_unit is None) or lot.missing_cost,
                buy_movement_id=lot.movement_id, cost_missing=lot.missing_cost,
                sell_movement_id=ev.movement_id, sell_wallet_id=ev.wallet_id,
            ))
        lot.remaining -= take
        qty_left -= take
        if lot.remaining <= 0:
            queue.popleft()
