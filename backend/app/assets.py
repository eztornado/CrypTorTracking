"""Asset registry helpers shared by importers and chain connectors."""
from __future__ import annotations

from typing import Optional

from sqlmodel import Session, select

from .models import Asset, Chain

FIAT_SYMBOLS = {"EUR", "USD", "GBP", "CHF", "JPY"}
# Stable/known assets whose FIFO pool should be the bare symbol regardless of chain.
KNOWN_GROUPED = {"USDC", "USDT", "DAI", "BTC", "ETH", "WBTC", "WETH", "BNB", "SOL", "SUI", "HBAR"}
# EVM addresses are case-insensitive hex; Solana mints (base58) and Sui coin
# types (::Module::STRUCT) are case-SENSITIVE and must be preserved verbatim, or
# price lookups by contract fail.
_EVM_CHAINS = {
    Chain.ETHEREUM, Chain.BSC, Chain.BASE, Chain.LINEA, Chain.ARBITRUM,
    Chain.POLYGON, Chain.OPTIMISM, Chain.AVAX, Chain.HYPE,
}


def normalize_symbol(symbol: str) -> str:
    return symbol.strip().upper()


def normalize_contract(contract: Optional[str], chain: Optional[Chain]) -> Optional[str]:
    if not contract:
        return None
    return contract.lower() if chain in _EVM_CHAINS else contract


def default_fifo_key(symbol: str, chain: Optional[Chain], contract: Optional[str]) -> str:
    """Pool key for FIFO. Same key => same homogeneous asset.

    For well-known assets we pool by symbol (USDC on BSC == USDC on BASE for the
    user's purposes). For long-tail tokens we keep chain+contract distinct to
    avoid accidentally merging two different memecoins that share a ticker.
    """
    sym = normalize_symbol(symbol)
    if sym in FIAT_SYMBOLS or sym in KNOWN_GROUPED:
        return sym
    contract = normalize_contract(contract, chain)
    if contract:
        return f"{(chain.value if chain else '?')}:{contract}"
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
    is_nft: bool = False,
) -> Asset:
    sym = normalize_symbol(symbol)
    contract = normalize_contract(contract_address, chain)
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
        if is_nft and not asset.is_nft:
            asset.is_nft, changed = True, True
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
        is_nft=is_nft,
        fifo_key=default_fifo_key(sym, chain, contract),
    )
    session.add(asset)
    session.flush()  # assign id
    return asset
