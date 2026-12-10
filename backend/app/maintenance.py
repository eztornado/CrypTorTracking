"""Data-integrity maintenance: re-pooling and wrapped-token de-duplication.

These formalise fixes we discovered against real data so they can be re-run
after any sync (the connectors already prevent recurrence going forward):

* repool_assets — a placeholder symbol later resolved to a grouped major (e.g. a
  mint-prefix asset turns out to be WSOL) must join the major's FIFO pool.
* dedup_wrapped_legs — Helius reports the same SOL twice on wrap/unwrap (WSOL
  token transfer + native SOL transfer). We collapse duplicate legs that share a
  fifo_key, direction and amount but come from DIFFERENT assets (the wrap
  pattern). The different-asset rule keeps distinct NFTs (same collection asset,
  amount 1) safe.
"""
from __future__ import annotations

from collections import defaultdict

from sqlmodel import Session, select

from .assets import KNOWN_GROUPED, default_fifo_key
from .models import Asset, Movement, Transaction


def repool_assets(session: Session) -> int:
    """Recompute fifo_key for grouped majors whose key drifted (idempotent)."""
    fixed = 0
    for a in session.exec(select(Asset).where(Asset.symbol.in_(KNOWN_GROUPED))).all():
        want = default_fifo_key(a.symbol, a.chain, a.contract_address)
        if a.fifo_key != want:
            a.fifo_key = want
            session.add(a)
            fixed += 1
    if fixed:
        session.commit()
        from .tax.service import clear_balance_cache
        clear_balance_cache()
    return fixed


def dedup_wrapped_legs(session: Session) -> int:
    """Remove native+wrapped duplicate legs of the same asset within a tx."""
    fifo_by_asset = {
        a.id: (a.fifo_key, a.symbol)
        for a in session.exec(select(Asset)).all()
    }
    movements = session.exec(select(Movement)).all()

    groups: dict[tuple, list[Movement]] = defaultdict(list)
    for m in movements:
        fk, _sym = fifo_by_asset.get(m.asset_id, ("?", "?"))
        groups[(m.transaction_id, fk, m.direction.value, format(m.amount, "f"))].append(m)

    deleted = 0
    for ms in groups.values():
        if len(ms) < 2:
            continue
        # Only collapse when the duplicate spans DIFFERENT assets (native+wrapped);
        # identical-asset repeats (e.g. distinct NFTs in one tx) are left intact.
        if len({m.asset_id for m in ms}) < 2:
            continue
        # Keep the native leg (no contract) when present, else the first.
        ms.sort(key=lambda m: 0 if not _has_contract(session, m, fifo_by_asset) else 1)
        for m in ms[1:]:
            session.delete(m)
            deleted += 1
    if deleted:
        session.commit()
        from .tax.service import clear_balance_cache
        clear_balance_cache()
    return deleted


def _has_contract(session: Session, mv: Movement, _cache) -> bool:
    a = session.get(Asset, mv.asset_id)
    return bool(a and a.contract_address)


def run_all(session: Session) -> dict:
    return {
        "repooled": repool_assets(session),
        "deduped": dedup_wrapped_legs(session),
    }
