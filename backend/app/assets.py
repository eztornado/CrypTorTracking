"""Asset registry helpers shared by importers and chain connectors."""
from __future__ import annotations

from typing import Optional

from sqlmodel import Session, select

from .models import Asset, Chain

FIAT_SYMBOLS = {"EUR", "USD", "GBP", "CHF", "JPY"}
# Stable/known assets whose FIFO pool should be the bare symbol regardless of chain.
KNOWN_GROUPED = {"USDC", "USDT", "DAI", "BTC", "ETH", "WBTC", "WETH", "BNB", "SOL", "SUI", "HBAR"}


def normalize_symbol(symbol: str) -> str:
    return symbol.strip().upper()


def default_fifo_key(symbol: str, chain: Optional[Chain], contract: Optional[str]) -> str:
    """Pool key for FIFO. Same key => same homogeneous asset.

    For well-known assets we pool by symbol (USDC on BSC == USDC on BASE for the
    user's purposes). For long-tail tokens we keep chain+contract distinct to
    avoid accidentally merging two different memecoins that share a ticker.
    """
    sym = normalize_symbol(symbol)
    if sym in FIAT_SYMBOLS or sym in KNOWN_GROUPED:
        return sym
    if contract:
        return f"{(chain.value if chain else '?')}:{contract.lower()}"
    return sym


def get_or_create_asset(
    session: Session,
    symbol: str,
    *,
    chain: Optional[Chain] = None,
    contract_address: Optional[str] = None,
    decimals: Optional[int] = None,
    name: Optional[str] = None,
    coingecko_id: Optional[str] = None,
) -> Asset:
    sym = normalize_symbol(symbol)
    contract = contract_address.lower() if contract_address else None
    is_fiat = sym in FIAT_SYMBOLS

    stmt = select(Asset).where(Asset.symbol == sym)
    if contract:
        stmt = stmt.where(Asset.contract_address == contract)
    else:
        stmt = stmt.where(Asset.contract_address.is_(None))
    if chain is not None:
        stmt = stmt.where(Asset.chain == chain)
    asset = session.exec(stmt).first()
    if asset:
        # Backfill metadata we may have learned later.
        changed = False
        if decimals is not None and asset.decimals is None:
            asset.decimals, changed = decimals, True
        if name and not asset.name:
            asset.name, changed = name, True
        if coingecko_id and not asset.coingecko_id:
            asset.coingecko_id, changed = coingecko_id, True
        if changed:
            session.add(asset)
        return asset

    asset = Asset(
        symbol=sym,
        name=name,
        chain=chain,
        contract_address=contract,
        decimals=decimals,
        coingecko_id=coingecko_id,
        is_fiat=is_fiat,
        fifo_key=default_fifo_key(sym, chain, contract),
    )
    session.add(asset)
    session.flush()  # assign id
    return asset
