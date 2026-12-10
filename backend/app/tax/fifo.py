"""Global FIFO engine for Spanish crypto taxation.

Spain requires FIFO for homogeneous assets, and a crypto<->crypto swap is a
disposal (*permuta*) valued at market price in EUR. This engine pools every unit
of an asset (by ``fifo_key``) into one chronological queue and matches each
disposal against the oldest lots first, producing per-disposal rows that mirror
CoinTracking's detail tables.

The engine is pure: it consumes plain ``LedgerEvent`` records and returns
results, so it is trivially unit-testable and independent of the ORM/HTTP layers.

Calculation-integrity notes
---------------------------
* Ordering is fully deterministic: same-instant events are processed
  acquisitions-first, then by ``movement_id``/``sequence``. Without this, two
  runs over the same data could consume different lots.
* A disposal whose proceeds are unknown is no longer silently valued at 0 and
  mixed into totals. It is emitted with ``proceeds_missing=True`` so the report
  layer can keep it out of the headline figure and show it separately.
* A disposal with no acquisition on record is flagged with ``cost_missing``
  (instead of pretending its cost basis is 0).
* Non-taxable outflows (withdrawals / DeFi exits) that consume lots are recorded
  in ``removed`` so the report can quantify how much cost basis was removed and
  warn about unmatched exits.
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
    tx_id: int | None = None         # transaction id (diagnostics / grouping)
    sequence: int = 0                # stable tie-breaker for events without ids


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
    # True when the *sale* side has no EUR valuation. Kept separate from
    # ``cost_missing`` so the report can explain exactly what is missing.
    proceeds_missing: bool = False
    # True when the consumed acquisition lot had no EUR cost basis.
    cost_missing: bool = False
    buy_movement_id: int | None = None   # acquisition lot feeding this disposal
    sell_movement_id: int | None = None  # the disposal's own movement
    sell_wallet_id: int | None = None    # wallet where the disposal settled
    buy_wallet: str | None = None        # acquisition wallet label (filled in service)

    @property
    def needs_price(self) -> bool:
        """Backwards-compatible alias: any side of the operation is unvalued."""
        return self.proceeds_missing or self.cost_missing

    @property
    def complete(self) -> bool:
        """Both sides are valued; safe to include in the headline totals."""
        return not self.proceeds_missing and not self.cost_missing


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
class RemovedRow:
    """Cost basis removed from the pool by a non-taxable outflow."""
    fifo_key: str
    symbol: str
    when: datetime
    quantity: Decimal
    cost_basis_eur: Decimal
    source: str
    movement_id: int | None = None
    wallet_id: int | None = None
    uncovered_quantity: Decimal = ZERO   # quantity with no acquisition on record

    @property
    def matched(self) -> bool:
        return self.uncovered_quantity < self.quantity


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
    # Non-taxable outflows that consumed lots (LP exits, withdrawals, …).
    removed: list[RemovedRow] = field(default_factory=list)
    # Disposals whose acquisition was not on record (cost basis unknown).
    untraced: list[DisposalRow] = field(default_factory=list)


def _classify_direction(ev: LedgerEvent) -> str:
    """Return one of: acquire, dispose, remove, neutral — for this specific leg."""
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
    # can cover a sell (matches exchange convert semantics). Then use the
    # movement id / sequence so the result is deterministic across runs.
    role = 0 if _classify_direction(ev) == "acquire" else 1
    tie = ev.movement_id if ev.movement_id is not None else ev.sequence
    return (ev.when, role, tie)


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
    removed_cost = ZERO
    uncovered = ZERO

    while qty_left > 0:
        if not queue:
            if not record:
                # Removing coins with no lot on record: nothing left to consume,
                # but expose the uncovered quantity so the report can warn.
                uncovered += qty_left
                qty_left = ZERO
                break
            # No acquisition on record -> phantom lot with zero basis (flagged).
            take = qty_left
            cost = ZERO
            proceeds = (proceeds_per_unit * take) if proceeds_per_unit is not None else ZERO
            row = DisposalRow(
                fifo_key=ev.fifo_key, symbol=ev.symbol, quantity=take,
                acquired_at=None, sold_at=ev.when, buy_source="(desconocido)",
                sell_source=ev.source, cost_basis_eur=cost, proceeds_eur=proceeds,
                gain_eur=proceeds - cost, category=category,
                proceeds_missing=proceeds_per_unit is None, cost_missing=True,
                sell_movement_id=ev.movement_id, sell_wallet_id=ev.wallet_id,
            )
            result.disposals.append(row)
            result.untraced.append(row)
            qty_left = ZERO
            break

        lot = queue[0]
        take = min(qty_left, lot.remaining)
        cost = take * lot.cost_per_unit
        proceeds = (proceeds_per_unit * take) if proceeds_per_unit is not None else ZERO
        if record:
            row = DisposalRow(
                fifo_key=ev.fifo_key, symbol=ev.symbol, quantity=take,
                acquired_at=lot.acquired_at, sold_at=ev.when, buy_source=lot.source,
                sell_source=ev.source, cost_basis_eur=cost, proceeds_eur=proceeds,
                gain_eur=proceeds - cost, category=category,
                proceeds_missing=proceeds_per_unit is None,
                cost_missing=lot.missing_cost,
                buy_movement_id=lot.movement_id, sell_movement_id=ev.movement_id,
                sell_wallet_id=ev.wallet_id,
            )
            result.disposals.append(row)
        else:
            removed_cost += cost
        lot.remaining -= take
        qty_left -= take
        if lot.remaining <= 0:
            queue.popleft()

    if not record and (ev.amount > 0):
        result.removed.append(RemovedRow(
            fifo_key=ev.fifo_key, symbol=ev.symbol, when=ev.when,
            quantity=ev.amount, cost_basis_eur=removed_cost, source=ev.source,
            movement_id=ev.movement_id, wallet_id=ev.wallet_id,
            uncovered_quantity=uncovered,
        ))
