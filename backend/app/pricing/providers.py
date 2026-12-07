"""Upstream price/FX providers. All free, no API key required."""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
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


# --- CoinGecko Pro (coins/{id}/history -> EUR at any historical date) -------- #
_CG_ID_CACHE: dict[str, Optional[str]] = {}


def _cg_headers() -> dict:
    return {"accept": "application/json", "x-cg-pro-api-key": settings.coingecko_api_key}


def coingecko_id_for(asset: Asset, client: httpx.Client) -> Optional[str]:
    """Resolve a CoinGecko coin id for an asset (cached). Uses the known-symbol
    map, the asset's stored id, else GeckoTerminal's token->coingecko_coin_id."""
    if asset.coingecko_id:
        return asset.coingecko_id
    cg = SYMBOL_TO_CG.get(asset.symbol.upper())
    if cg:
        return cg
    if not asset.contract_address or asset.chain not in GT_NETWORK:
        return None
    key = f"{GT_NETWORK[asset.chain]}:{asset.contract_address}"
    if key in _CG_ID_CACHE:
        return _CG_ID_CACHE[key]
    info = _gt_get(client, f"/networks/{GT_NETWORK[asset.chain]}/tokens/{asset.contract_address}")
    cid = None
    if info:
        cid = info.get("data", {}).get("attributes", {}).get("coingecko_coin_id")
    _CG_ID_CACHE[key] = cid
    return cid


# Throttle CoinGecko to stay under the plan's 300 calls/min (0.22s spacing).
_CG_MIN_INTERVAL = 0.22
_cg_last_call = [0.0]


def _cg_throttle() -> None:
    wait = _CG_MIN_INTERVAL - (time.monotonic() - _cg_last_call[0])
    if wait > 0:
        time.sleep(wait)
    _cg_last_call[0] = time.monotonic()


def fetch_coingecko_history_eur(
    coin_id: str, day: date, client: httpx.Client
) -> Optional[Decimal]:
    """EUR price of a listed coin on a given day (works at any historical date)."""
    if not settings.coingecko_api_key:
        return None
    url = f"{settings.coingecko_pro_base}/coins/{coin_id}/history"
    params = {"date": day.strftime("%d-%m-%Y"), "localization": "false"}
    for _ in range(4):
        _cg_throttle()
        try:
            r = client.get(url, params=params, headers=_cg_headers())
            if r.status_code == 429:           # rate limited -> back off and retry
                time.sleep(2)
                continue
            if r.status_code != 200:
                return None
            eur = r.json().get("market_data", {}).get("current_price", {}).get("eur")
            return Decimal(str(eur)) if eur is not None else None
        except (httpx.HTTPError, ValueError, KeyError):
            return None
    return None


_FX_CACHE: dict[tuple[str, date], Decimal] = {}


def fetch_fiat_to_eur(
    symbol: str, day: date, client: httpx.Client
) -> Optional[Decimal]:
    """EUR per 1 unit of ``symbol`` on ``day`` (ECB rates via Frankfurter).

    Weekend/holiday dates have no ECB fixing, so we walk back up to four days
    and reuse the last published rate. Returning ``None`` here used to make
    USD/GBP legs unvalued and silently broke trade valuations.
    """
    symbol = symbol.upper()
    if symbol == "EUR":
        return Decimal("1")
    key = (symbol, day)
    if key in _FX_CACHE:
        return _FX_CACHE[key]
    for offset in range(5):
        d = day - timedelta(days=offset)
        url = f"{settings.fx_base}/{d.isoformat()}"
        try:
            resp = client.get(url, params={"base": symbol, "symbols": "EUR"})
            if resp.status_code != 200:
                continue
            rate = resp.json().get("rates", {}).get("EUR")
            if rate is not None:
                val = Decimal(str(rate))
                _FX_CACHE[key] = val
                return val
        except (httpx.HTTPError, ValueError, KeyError):
            continue
    return None


def fetch_usd_to_eur(day: date, client: httpx.Client) -> Optional[Decimal]:
    """EUR per 1 USD on the given day (ECB rates via Frankfurter)."""
    return fetch_fiat_to_eur("USD", day, client)
