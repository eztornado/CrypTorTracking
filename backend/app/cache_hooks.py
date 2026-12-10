"""Invalidate derived caches after commits that change ledger data.

Balances are cached by a data fingerprint, but the fingerprint memo has a short
TTL. This hook is the safety net for *new* write paths: any commit that touches
``Movement``, ``Asset`` or ``Transaction`` clears the balance cache immediately,
so callers do not have to remember to call ``clear_balance_cache()``.

Bulk ``update()``/``delete()`` statements executed through ``session.exec`` do
not populate the ORM unit of work, so this hook cannot see them. Those paths
must call ``clear_balance_cache()`` explicitly (or rely on the SQLite
``PRAGMA data_version`` check / TTL in ``tax.service``).
"""
from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.orm import Session as ORMSession

_HOOKS_INSTALLED = "_cryptotracking_balance_hooks"


def _touches_balances(session: ORMSession) -> bool:
    from .models import Asset, Movement, Transaction

    watched = (Asset, Movement, Transaction)
    return any(
        isinstance(obj, watched)
        for obj in (*session.new, *session.dirty, *session.deleted)
    )


def _mark_balances_dirty(session, flush_context, instances) -> None:  # noqa: ARG001
    # At ``after_commit`` time the unit of work is already empty, so the mark
    # must be computed here and only read later.
    if _touches_balances(session):
        session.info["_balances_dirty"] = True


def _clear_balances_after_commit(session) -> None:
    if session.info.pop("_balances_dirty", False):
        from .tax.service import clear_balance_cache

        clear_balance_cache()


def _clear_balances_after_rollback(session) -> None:
    session.info.pop("_balances_dirty", False)


def _install_hooks() -> None:
    """Register the listeners once, even across module reloads/aliases."""
    if getattr(ORMSession, _HOOKS_INSTALLED, False):
        return
    event.listen(ORMSession, "before_flush", _mark_balances_dirty)
    event.listen(ORMSession, "after_commit", _clear_balances_after_commit)
    event.listen(ORMSession, "after_rollback", _clear_balances_after_rollback)
    setattr(ORMSession, _HOOKS_INSTALLED, True)


_install_hooks()
