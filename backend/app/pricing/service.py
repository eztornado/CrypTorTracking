"""Resolve EUR valuations for movements, caching prices in SQLite."""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

import httpx
from sqlmodel import Session, select

from ..config import settings
from ..models import Asset, Direction, Movement, PriceCache, PriceOverride, Transaction, TxType
from .providers import (
    coingecko_id_for,
    defillama_coin_id,
    fetch_coingecko_history_eur,
    fetch_defillama_usd,
    fetch_fiat_to_eur,
    fetch_geckoterminal_usd,
    fetch_usd_to_eur,
)

ZERO = Decimal("0")
VALUE_QUANTUM = Decimal("0.0000000001")
_SOURCE_PRIORITY = {
    "manual": 50,
    "binance_eur": 40,
    "fiat": 40,
    "fiat_fx": 39,
    "coingecko": 30,
    "defillama": 20,
    "geckoterminal": 10,
    "stored": 5,
    "trade_implied": 0,
}


def _quantize_value(value: Decimal) -> Decimal:
    return value.quantize(VALUE_QUANTUM, rounding=ROUND_HALF_UP)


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
        symbol = asset.symbol.upper()
        if symbol == "EUR":
            return Decimal("1"), "fiat"
        # Manual overrides are sacred for fiat too: the user may need to correct
        # a specific ECB fixing (weekend, holiday, or a different rate source).
        override = session.exec(
            select(PriceOverride).where(
                PriceOverride.asset_id == asset.id, PriceOverride.day == day
            )
        ).first()
        if override:
            return override.price_eur, "manual"
        fx = fetch_fiat_to_eur(symbol, day, client)
        if fx is None:
            return None, "fx-missing"
        return fx, "fiat_fx"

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


def _resolve_cached(
    session: Session,
    asset: Asset,
    day: date,
    client: httpx.Client,
    cache: dict[tuple[int, date], tuple[Optional[Decimal], str]],
) -> tuple[Optional[Decimal], str]:
    key = (asset.id, day)
    if key not in cache:
        cache[key] = resolve_price_eur(session, asset, day, client)
    return cache[key]


def _leg_plan(
    session: Session,
    mv: Movement,
    asset: Asset,
    day: date,
    client: httpx.Client,
    cache: dict[tuple[int, date], tuple[Optional[Decimal], str]],
) -> dict:
    """Resolve one movement leg without writing it yet."""
    # Manual values are sacred: never overwrite them.
    if mv.price_is_manual and mv.value_eur is not None:
        return {
            "mv": mv, "asset": asset, "value": mv.value_eur, "price": mv.price_eur,
            "source": mv.price_source or "manual", "locked": True,
        }
    # A previously stored (non-manual) value can be used as a reference, but a
    # TRADE may still be revalued as a whole to keep both legs consistent.
    if mv.value_eur is not None and not mv.needs_price:
        return {
            "mv": mv, "asset": asset, "value": mv.value_eur, "price": mv.price_eur,
            "source": mv.price_source or "stored", "locked": False,
        }

    price, source = _resolve_cached(session, asset, day, client, cache)
    value = _quantize_value(price * mv.amount) if price is not None else None
    return {
        "mv": mv, "asset": asset, "value": value, "price": price,
        "source": source, "locked": False,
    }


def _set_plan_value(plan: dict, value: Decimal, source: str) -> None:
    plan["value"] = _quantize_value(value)
    plan["price"] = (plan["value"] / plan["mv"].amount) if plan["mv"].amount else None
    plan["source"] = source


def _apply_plan(plan: dict) -> bool:
    """Persist a resolved plan. Returns True when the row actually changed."""
    mv: Movement = plan["mv"]
    if plan["value"] is None:
        return False
    changed = (
        mv.value_eur != plan["value"]
        or mv.price_eur != plan["price"]
        or mv.price_source != plan["source"]
        or mv.needs_price
    )
    if not changed:
        return False
    mv.value_eur = plan["value"]
    mv.price_eur = plan["price"]
    mv.price_source = plan["source"]
    mv.needs_price = False
    return True


def _plan_transaction(
    session: Session,
    tx: Transaction,
    movements: list[Movement],
    client: httpx.Client,
    cache: dict[tuple[int, date], tuple[Optional[Decimal], str]],
) -> tuple[list[dict], list[str]]:
    """Build a coherent valuation plan for a whole transaction.

    A trade is *one* economic operation: both main legs should carry the same
    EUR trade value. Valuing each leg independently (the old behaviour) creates
    phantom gains/losses when the two price sources disagree. Fee legs are valued
    at the per-unit price of the asset in the same trade — not at the full trade
    value (the old importer duplicated the EUR total on every leg).
    """
    day = tx.datetime_utc.date()
    warnings: list[str] = []
    plans: list[dict] = []
    for mv in movements:
        asset = session.get(Asset, mv.asset_id)
        if asset is None:
            continue
        plans.append(_leg_plan(session, mv, asset, day, client, cache))

    if tx.type != TxType.TRADE:
        return plans, warnings

    non_fee = [p for p in plans if p["mv"].direction != Direction.FEE]
    fee_plans = [p for p in plans if p["mv"].direction == Direction.FEE]
    fiat_non_fee = [p for p in non_fee if p["asset"].is_fiat]
    crypto_non_fee = [p for p in non_fee if not p["asset"].is_fiat]

    # 1) A fiat leg (EUR, USD, …) is the most reliable trade value.
    trade_value: Optional[Decimal] = None
    if fiat_non_fee:
        values = [p["value"] for p in fiat_non_fee if p["value"] is not None]
        if values:
            trade_value = sum(values, ZERO)

    # 2) Otherwise use the most reliable already-valued crypto leg. Ties go to
    #    the OUT leg (proceeds of the disposal).
    if trade_value is None:
        candidates = [p for p in crypto_non_fee if p["value"] is not None]
        if candidates:
            best = max(
                candidates,
                key=lambda p: (
                    _SOURCE_PRIORITY.get(p["source"], 0),
                    1 if p["mv"].direction == Direction.OUT else 0,
                ),
            )
            trade_value = best["value"]

    # 3) Typical swap: one IN and one OUT. Force both to the same trade value.
    ins = [p for p in crypto_non_fee if p["mv"].direction == Direction.IN]
    outs = [p for p in crypto_non_fee if p["mv"].direction == Direction.OUT]
    if trade_value is not None:
        if len(ins) == 1 and len(outs) == 1:
            for p in (ins[0], outs[0]):
                if not p["locked"]:
                    _set_plan_value(p, trade_value, "trade_implied")
        elif len(ins) == 1 and not outs and not ins[0]["locked"]:
            _set_plan_value(ins[0], trade_value, "trade_implied")
        elif len(outs) == 1 and not ins and not outs[0]["locked"]:
            _set_plan_value(outs[0], trade_value, "trade_implied")
        elif len(ins) > 1 or len(outs) > 1:
            warnings.append(
                f"Trade con varias patas ({tx.datetime_utc.date()}): se valoran "
                "por separado; revisa el detalle."
            )

    # 4) Fees in crypto are disposals of the fee asset. Use the per-unit price of
    #    that same asset in the main legs; fall back to its own market price.
    for p in fee_plans:
        if p["locked"]:
            continue
        ref = next(
            (q for q in crypto_non_fee
             if q["asset"].id == p["asset"].id and q["price"] is not None),
            None,
        )
        if ref is not None:
            _set_plan_value(p, ref["price"] * p["mv"].amount, f"{ref['source']}:fee")

    return plans, warnings


def value_missing_movements(session: Session, limit: int = 1000) -> dict:
    """Value transactions that still contain at least one unpriced movement.

    Returns a summary with ``resolved`` (newly filled), ``revalued`` (existing
    non-manual values corrected for trade consistency) and ``failed`` (still
    missing a price). Processing is transaction-level so a swap is always valued
    as one operation.
    """
    tx_ids = session.exec(
        select(Movement.transaction_id)
        .where(Movement.needs_price == True)  # noqa: E712
        .distinct()
        .limit(limit)
    ).all()
    txs = session.exec(
        select(Transaction)
        .where(Transaction.id.in_(tx_ids))
        .order_by(Transaction.datetime_utc, Transaction.id)
    ).all() if tx_ids else []

    resolved = revalued = failed = 0
    failures: list[str] = []
    warnings: list[str] = []
    cache: dict[tuple[int, date], tuple[Optional[Decimal], str]] = {}

    with httpx.Client(timeout=settings.http_timeout_seconds) as client:
        for tx in txs:
            movements = session.exec(
                select(Movement).where(Movement.transaction_id == tx.id)
            ).all()
            plans, tx_warnings = _plan_transaction(session, tx, movements, client, cache)
            warnings.extend(tx_warnings)
            for plan in plans:
                mv: Movement = plan["mv"]
                was_missing = mv.needs_price
                if _apply_plan(plan):
                    session.add(mv)
                    if was_missing:
                        resolved += 1
                    else:
                        revalued += 1
                if mv.needs_price:
                    failed += 1
                    if len(failures) < 25:
                        asset = plan["asset"]
                        failures.append(
                            f"{asset.symbol} @ {tx.datetime_utc.date()} ({plan['source']})"
                        )
        session.commit()
        from ..tax.service import clear_balance_cache
        clear_balance_cache()

    return {
        "resolved": resolved,
        "revalued": revalued,
        "failed": failed,
        "failures": failures,
        "warnings": warnings,
    }
