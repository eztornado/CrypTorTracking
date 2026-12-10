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

_HOOKS_ATTR = "_cryptotracking_balance_hooks"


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
    """Register the listeners once, even across reloads or test teardown."""
    hooks = getattr(ORMSession, _HOOKS_ATTR, {})
    for name, current in (
        ("before_flush", _mark_balances_dirty),
        ("after_commit", _clear_balances_after_commit),
        ("after_rollback", _clear_balances_after_rollback),
    ):
        stored = hooks.get(name)
        if stored is not None and event.contains(ORMSession, name, stored):
            continue
        if stored is not None:
            try:
                event.remove(ORMSession, name, stored)
            except Exception:
                pass
        if not event.contains(ORMSession, name, current):
            event.listen(ORMSession, name, current)
        hooks[name] = current
    setattr(ORMSession, _HOOKS_ATTR, hooks)


_install_hooks()
