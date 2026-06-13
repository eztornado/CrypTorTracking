"""Upstream price/FX providers. All free, no API key required."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

import httpx

from ..config import settings
from ..models import Asset, Chain

# DefiLlama chain slugs for the networks we support.
DL_CHAIN = {
    Chain.ETHEREUM: "ethereum",
    Chain.BSC: "bsc",
    Chain.BASE: "base",
    Chain.LINEA: "linea",
    Chain.ARBITRUM: "arbitrum",
    Chain.POLYGON: "polygon",
    Chain.OPTIMISM: "optimism",
    Chain.AVAX: "avax",
    Chain.SOLANA: "solana",
    Chain.SUI: "sui",
    Chain.HEDERA: "hedera",
    Chain.HYPE: "hyperliquid",
}

# Minimal symbol -> CoinGecko id map for native/well-known assets without a
# contract address. Extend freely.
SYMBOL_TO_CG = {
    "BTC": "bitcoin", "ETH": "ethereum", "BNB": "binancecoin", "SOL": "solana",
    "SUI": "sui", "HBAR": "hedera-hashgraph", "USDC": "usd-coin", "USDT": "tether",
    "DAI": "dai", "WBTC": "wrapped-bitcoin", "WETH": "weth", "MATIC": "matic-network",
    "ARB": "arbitrum", "OP": "optimism", "LINK": "chainlink", "AVAX": "avalanche-2",
}


def defillama_coin_id(asset: Asset) -> Optional[str]:
    """Build the DefiLlama coin identifier for an asset, or None if unknown."""
    if asset.contract_address and asset.chain in DL_CHAIN:
        return f"{DL_CHAIN[asset.chain]}:{asset.contract_address}"
    if asset.coingecko_id:
        return f"coingecko:{asset.coingecko_id}"
    cg = SYMBOL_TO_CG.get(asset.symbol.upper())
    if cg:
        return f"coingecko:{cg}"
    return None


def fetch_defillama_usd(
    coin_id: str, day: date, client: httpx.Client
) -> tuple[Optional[Decimal], Optional[str]]:
    """Historical USD price at ~noon UTC of the given day, plus the token symbol
    DefiLlama reports (used to fix placeholder names)."""
    ts = int(datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc).timestamp())
    url = f"{settings.defillama_base}/prices/historical/{ts}/{coin_id}"
    try:
        resp = client.get(url, params={"searchWidth": "12h"})
        resp.raise_for_status()
        coins = resp.json().get("coins", {})
        entry = coins.get(coin_id)
        if entry and "price" in entry:
            return Decimal(str(entry["price"])), entry.get("symbol")
    except (httpx.HTTPError, ValueError, KeyError):
        return None, None
    return None, None


_FX_CACHE: dict[date, Decimal] = {}


def fetch_usd_to_eur(day: date, client: httpx.Client) -> Optional[Decimal]:
    """EUR per 1 USD on the given day (ECB rates via Frankfurter)."""
    if day in _FX_CACHE:
        return _FX_CACHE[day]
    url = f"{settings.fx_base}/{day.isoformat()}"
    try:
        resp = client.get(url, params={"base": "USD", "symbols": "EUR"})
        resp.raise_for_status()
        rate = resp.json().get("rates", {}).get("EUR")
        if rate is not None:
            val = Decimal(str(rate))
            _FX_CACHE[day] = val
            return val
    except (httpx.HTTPError, ValueError, KeyError):
        return None
    return None
