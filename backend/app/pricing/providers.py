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


# --- GeckoTerminal (DEX-native; covers memecoins DefiLlama misses) ----------- #
# Free OHLCV is limited to ~180 days, but token names work at any age.
GT_NETWORK = {
    Chain.ETHEREUM: "eth",
    Chain.BSC: "bsc",
    Chain.BASE: "base",
    Chain.LINEA: "linea",
    Chain.ARBITRUM: "arbitrum",
    Chain.POLYGON: "polygon_pos",
    Chain.OPTIMISM: "optimism",
    Chain.AVAX: "avax",
    Chain.SOLANA: "solana",
    Chain.SUI: "sui-network",
    Chain.HEDERA: "hedera-hashgraph",
}
_GT_POOL_CACHE: dict[str, Optional[str]] = {}      # "net:addr" -> top pool addr
_GT_SYMBOL_CACHE: dict[str, Optional[str]] = {}


def _gt_get(client: httpx.Client, path: str, params: dict | None = None) -> Optional[dict]:
    try:
        r = client.get(f"{settings.geckoterminal_base}{path}", params=params or {},
                       headers={"accept": "application/json"})
        if r.status_code != 200:
            return None
        return r.json()
    except httpx.HTTPError:
        return None


def gt_token_pool_and_symbol(
    chain: Chain, contract: str, client: httpx.Client
) -> tuple[Optional[str], Optional[str]]:
    """Return (top_pool_address, symbol) for a token, cached per token."""
    net = GT_NETWORK.get(chain)
    if not net or not contract:
        return None, None
    key = f"{net}:{contract}"
    if key in _GT_POOL_CACHE:
        return _GT_POOL_CACHE[key], _GT_SYMBOL_CACHE.get(key)

    data = _gt_get(client, f"/networks/{net}/tokens/{contract}/pools", {"page": 1})
    pool = symbol = None
    pools = (data or {}).get("data", []) if data else []
    if pools:
        attrs = pools[0].get("attributes", {})
        pool = attrs.get("address")
    info = _gt_get(client, f"/networks/{net}/tokens/{contract}")
    if info:
        symbol = info.get("data", {}).get("attributes", {}).get("symbol")
    _GT_POOL_CACHE[key] = pool
    _GT_SYMBOL_CACHE[key] = symbol
    return pool, symbol


def fetch_geckoterminal_usd(
    chain: Chain, contract: str, day: date, client: httpx.Client
) -> tuple[Optional[Decimal], Optional[str]]:
    """Historical USD price (≤180 days) + symbol. Older dates return (None, symbol)."""
    net = GT_NETWORK.get(chain)
    pool, symbol = gt_token_pool_and_symbol(chain, contract, client)
    if not net or not pool:
        return None, symbol
    ts = int(datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc).timestamp())
    data = _gt_get(client, f"/networks/{net}/pools/{pool}/ohlcv/day",
                   {"aggregate": 1, "before_timestamp": ts, "limit": 1,
                    "currency": "usd", "token": "base"})
    if not data:
        return None, symbol  # likely older than the free 180-day window
    ohlcv = data.get("data", {}).get("attributes", {}).get("ohlcv_list", [])
    if ohlcv and len(ohlcv[0]) >= 5 and ohlcv[0][4]:
        return Decimal(str(ohlcv[0][4])), symbol  # close price
    return None, symbol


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
