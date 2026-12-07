"""Shared connector contract + the transfer->Transaction normaliser.

Every chain connector only has to produce a flat list of ``RawTransfer`` records
(what moved, in/out of the wallet, in which tx). The normaliser then groups them
by transaction hash and infers the canonical event:

* OUT of asset A **and** IN of asset B in the same tx  -> TRADE (a DEX swap / LP).
* only IN                                              -> DEPOSIT (or INCOME if
                                                          flagged by the connector).
* only OUT                                             -> WITHDRAWAL.
* NFT legs                                             -> kept, tagged as NFT.
* native gas spent by the wallet                       -> FEE leg.

This captures the *value flows* correctly for FIFO regardless of the specific
DeFi protocol; the user can refine the type/category afterwards in the UI.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlmodel import Session, select

from ..assets import get_or_create_asset
from ..models import (
    Chain,
    Direction,
    Movement,
    Transaction,
    TxType,
    Wallet,
)

ZERO = Decimal("0")
# Burn/mint sentinel + common reward senders -> hint income on pure inbound txs.
ZERO_ADDR = "0x0000000000000000000000000000000000000000"


@dataclass
class RawTransfer:
    tx_hash: str
    when: datetime
    direction: Direction          # IN or OUT relative to the wallet
    symbol: str
    amount: Decimal               # human units (already scaled by decimals)
    contract: Optional[str] = None
    decimals: Optional[int] = None
    counterparty: Optional[str] = None
    is_nft: bool = False
    token_id: Optional[str] = None
    is_fee: bool = False          # native gas paid by the wallet
    income_hint: Optional[TxType] = None  # connector may pre-classify (staking…)
    chain: Optional[Chain] = None  # actual chain (for multi-chain EVM scans)


@dataclass
class SyncResult:
    new_transactions: int = 0
    new_movements: int = 0
    skipped_existing: int = 0
    needs_price: int = 0
    warnings: list[str] = field(default_factory=list)


class ChainConnector(abc.ABC):
    chain: Chain

    @abc.abstractmethod
    def fetch_transfers(self, address: str) -> list[RawTransfer]:
        """Return every value transfer touching ``address`` on this chain."""
        raise NotImplementedError

    def iter_transfer_batches(self, address: str):
        """Yield transfers in batches for incremental, streamed syncing.

        Default: a single batch with everything. Connectors over slow/paginated
        APIs (Sui, Solana) override this to yield one page at a time so a huge
        history commits progressively instead of blocking. Each batch MUST hold
        complete transactions (all legs of a tx in the same batch) so grouping by
        hash stays correct.
        """
        yield self.fetch_transfers(address)


def _classify(group: list[RawTransfer]) -> TxType:
    non_fee = [t for t in group if not t.is_fee]
    ins = [t for t in non_fee if t.direction == Direction.IN]
    outs = [t for t in non_fee if t.direction == Direction.OUT]
    in_assets = {(t.symbol, t.contract) for t in ins}
    out_assets = {(t.symbol, t.contract) for t in outs}

    if ins and any(t.income_hint for t in ins) and not outs:
        return next(t.income_hint for t in ins if t.income_hint)
    if in_assets and out_assets and in_assets != out_assets:
        return TxType.TRADE                 # swap / LP action
    if ins and not outs:
        return TxType.DEPOSIT
    if outs and not ins:
        return TxType.WITHDRAWAL
    return TxType.TRANSFER                   # same asset in & out, or noise


def normalise_and_store(
    session: Session,
    wallet: Wallet,
    transfers: list[RawTransfer],
) -> SyncResult:
    """Group transfers by tx hash, persist, and stamp last_synced_at (one-shot)."""
    result = store_transfers(session, wallet, transfers)
    wallet.last_synced_at = datetime.now().astimezone()
    session.add(wallet)
    session.commit()
    return result


def store_transfers(
    session: Session,
    wallet: Wallet,
    transfers: list[RawTransfer],
    result: SyncResult | None = None,
) -> SyncResult:
    """Group one batch of transfers by tx hash and persist canonical rows.

    Commits at the end of the batch so progress is durable. Pass a shared
    ``result`` to accumulate totals across batches.
    """
    result = result or SyncResult()
    # Group by (chain, tx hash): the same hash can exist on two EVM chains, and
    # each leg of a tx must stay together.
    groups: dict[tuple, list[RawTransfer]] = {}
    for t in transfers:
        eff_chain = t.chain or wallet.chain
        groups.setdefault((eff_chain, t.tx_hash), []).append(t)

    for (eff_chain, tx_hash), group in groups.items():
        external_id = f"{eff_chain.value}:{tx_hash}"
        exists = session.exec(
            select(Transaction).where(Transaction.external_id == external_id)
        ).first()
        if exists:
            result.skipped_existing += 1
            continue

        when = min(t.when for t in group)
        ttype = _classify(group)
        tx = Transaction(
            datetime_utc=when, type=ttype, wallet_id=wallet.id,
            source=eff_chain.value, tx_hash=tx_hash, external_id=external_id,
        )
        session.add(tx)
        session.flush()

        for t in group:
            asset = get_or_create_asset(
                session, t.symbol, chain=eff_chain,
                contract_address=t.contract, decimals=t.decimals, is_nft=t.is_nft,
            )
            direction = Direction.FEE if t.is_fee else t.direction
            mv = Movement(
                transaction_id=tx.id, direction=direction, asset_id=asset.id,
                amount=abs(t.amount),
                needs_price=not asset.is_fiat and abs(t.amount) > 0,
            )
            session.add(mv)
            result.new_movements += 1
            if mv.needs_price:
                result.needs_price += 1
        result.new_transactions += 1

    session.commit()
    from ..tax.service import clear_balance_cache
    clear_balance_cache()
    return result
