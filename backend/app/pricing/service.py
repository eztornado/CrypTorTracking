"""Resolve EUR valuations for movements, caching prices in SQLite."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

import httpx
from sqlmodel import Session, select

from ..config import settings
from ..models import Asset, Movement, PriceCache, PriceOverride, Transaction
from .providers import (
    coingecko_id_for,
    defillama_coin_id,
    fetch_coingecko_history_eur,
    fetch_defillama_usd,
    fetch_geckoterminal_usd,
    fetch_usd_to_eur,
)


def _is_placeholder_symbol(asset: Asset) -> bool:
    """True if the asset's symbol is an auto-generated mint/address prefix."""
    if asset.symbol in ("UNKNOWN", "NFT"):
        return True
    if asset.contract_address:
        return asset.symbol.upper() == asset.contract_address[:6].upper()
    return False


def _backfill_symbol(session: Session, asset: Asset, dl_symbol: Optional[str]) -> None:
    """Replace a placeholder symbol with the real one, and re-pool if the new
    symbol is a grouped major (e.g. a mint-prefix asset turns out to be WSOL ->
    must join the SOL pool, not stay in its own chain:contract pool)."""
    if dl_symbol and _is_placeholder_symbol(asset) and dl_symbol.upper() != asset.symbol:
        from ..assets import default_fifo_key
        asset.symbol = dl_symbol.upper()
        asset.fifo_key = default_fifo_key(asset.symbol, asset.chain, asset.contract_address)
        session.add(asset)


def _cached(session: Session, cache_key: str, day: date) -> Optional[PriceCache]:
    return session.exec(
        select(PriceCache).where(PriceCache.cache_key == cache_key, PriceCache.day == day)
    ).first()


def resolve_price_eur(
    session: Session, asset: Asset, day: date, client: httpx.Client
) -> tuple[Optional[Decimal], str]:
    """Return (price_eur, source). Order: manual override, cache, DefiLlama,
    then GeckoTerminal (DEX-native; covers memecoins, but only ≤180 days free)."""
    if asset.is_fiat:
        return (Decimal("1") if asset.symbol.upper() == "EUR" else None, "fiat")

    override = session.exec(
        select(PriceOverride).where(
            PriceOverride.asset_id == asset.id, PriceOverride.day == day
        )
    ).first()
    if override:
        return override.price_eur, "manual"

    cache_key = f"a:{asset.id}"
    cached = _cached(session, cache_key, day)
    if cached and cached.price_eur is not None:
        return cached.price_eur, cached.source

    # 1) CoinGecko Pro: EUR directly, any historical date, for listed coins.
    cg_id = coingecko_id_for(asset, client)
    if cg_id:
        eur = fetch_coingecko_history_eur(cg_id, day, client)
        if eur is not None:
            pc = cached or PriceCache(cache_key=cache_key, day=day)
            pc.price_eur, pc.source = eur, "coingecko"
            session.add(pc)
            return eur, "coingecko"

    # 2) DefiLlama, 3) GeckoTerminal onchain (USD -> EUR via ECB FX).
    usd: Optional[Decimal] = None
    source = "not-found"
    coin_id = defillama_coin_id(asset)
    if coin_id:
        usd, dl_symbol = fetch_defillama_usd(coin_id, day, client)
        if usd is not None:
            source = "defillama"
            _backfill_symbol(session, asset, dl_symbol)

    if usd is None and asset.contract_address and asset.chain:
        gt_usd, gt_symbol = fetch_geckoterminal_usd(
            asset.chain, asset.contract_address, day, client
        )
        _backfill_symbol(session, asset, gt_symbol)  # name fix even w/o price
        if gt_usd is not None:
            usd, source = gt_usd, "geckoterminal"

    if usd is None:
        return None, source
    fx = fetch_usd_to_eur(day, client)
    if fx is None:
        return None, "fx-missing"
    eur = usd * fx

    pc = cached or PriceCache(cache_key=cache_key, day=day)
    pc.price_usd, pc.price_eur, pc.source = usd, eur, source
    session.add(pc)
    return eur, source


def value_missing_movements(session: Session, limit: int = 1000) -> dict:
    """Fill value_eur for movements flagged needs_price. Returns a summary."""
    movements = session.exec(
        select(Movement).where(Movement.needs_price == True).limit(limit)  # noqa: E712
    ).all()
    resolved = failed = 0
    failures: list[str] = []
    with httpx.Client(timeout=settings.http_timeout_seconds) as client:
        for mv in movements:
            asset = session.get(Asset, mv.asset_id)
            tx = session.get(Transaction, mv.transaction_id)
            day = tx.datetime_utc.date()
            price, source = resolve_price_eur(session, asset, day, client)
            if price is None:
                failed += 1
                if len(failures) < 25:
                    failures.append(f"{asset.symbol} @ {day} ({source})")
                continue
            mv.price_eur = price
            mv.value_eur = (price * mv.amount).quantize(Decimal("0.0000000001"))
            mv.price_source = source
            mv.needs_price = False
            session.add(mv)
            resolved += 1
        session.commit()
    return {"resolved": resolved, "failed": failed, "failures": failures}
