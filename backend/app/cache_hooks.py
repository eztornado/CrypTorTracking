"""Invalidate derived caches after commits that change ledger data.

Balances are cached by a data fingerprint, but the fingerprint memo has a short
TTL. This hook is the safety net for *new* write paths: any commit that touches
``Movement``, ``Asset`` or ``Transaction`` clears the balance cache immediately,
so callers do not have to remember to call ``clear_balance_cache()``.
"""
from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.orm import Session as ORMSession


def _touches_balances(session: ORMSession) -> bool:
    from .models import Asset, Movement, Transaction

    watched = (Asset, Movement, Transaction)
    return any(
        isinstance(obj, watched)
        for obj in (*session.new, *session.dirty, *session.deleted)
    )


@event.listens_for(ORMSession, "before_flush")
def _mark_balances_dirty(session, flush_context, instances) -> None:  # noqa: ARG001
    if _touches_balances(session):
        session.info["_balances_dirty"] = True


@event.listens_for(ORMSession, "after_commit")
def _clear_balances_after_commit(session) -> None:
    if session.info.pop("_balances_dirty", False):
        from .tax.service import clear_balance_cache

        clear_balance_cache()


@event.listens_for(ORMSession, "after_rollback")
def _clear_balances_after_rollback(session) -> None:
    session.info.pop("_balances_dirty", False)
