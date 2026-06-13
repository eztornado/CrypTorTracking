"""Drive wallet syncs through chain connectors.

Large histories (e.g. an active Sui wallet with 16k+ tx blocks over the public
RPC) take minutes, so syncs run in a background thread and commit incrementally,
page by page. The HTTP endpoint returns immediately; the UI polls ``sync_status``.
"""
from __future__ import annotations

import threading
from datetime import datetime

from sqlmodel import Session

from ..db import engine
from ..models import Wallet
from .base import SyncResult, store_transfers
from .registry import get_connector

_running: set[int] = set()
_lock = threading.Lock()


def is_running(wallet_id: int) -> bool:
    with _lock:
        return wallet_id in _running


def start_sync(wallet_id: int) -> None:
    """Validate and launch a background sync. Raises ValueError on bad config."""
    with Session(engine) as session:
        wallet = session.get(Wallet, wallet_id)
        if not wallet:
            raise ValueError("Wallet no encontrada.")
        if not wallet.address:
            raise ValueError("La wallet no tiene dirección que sincronizar.")
        if get_connector(wallet.chain) is None:
            raise ValueError(
                f"Aún no hay conector para '{wallet.chain.value if wallet.chain else '—'}'."
            )
    with _lock:
        if wallet_id in _running:
            raise ValueError("Esta wallet ya se está sincronizando.")
        _running.add(wallet_id)

    threading.Thread(target=_run_job, args=(wallet_id,), daemon=True).start()


def _run_job(wallet_id: int) -> None:
    try:
        with Session(engine) as session:
            wallet = session.get(Wallet, wallet_id)
            connector = get_connector(wallet.chain)
            wallet.sync_status = "running"
            wallet.sync_detail = "Iniciando…"
            session.add(wallet)
            session.commit()

            totals = SyncResult()
            try:
                for batch in connector.iter_transfer_batches(wallet.address):
                    store_transfers(session, wallet, batch, totals)
                    wallet.sync_detail = (
                        f"{totals.new_transactions} tx nuevas, "
                        f"{totals.skipped_existing} ya existentes"
                    )
                    session.add(wallet)
                    session.commit()
                wallet.sync_status = "done"
                wallet.last_synced_at = datetime.now().astimezone()
                detail = (
                    f"{totals.new_transactions} tx nuevas · "
                    f"{totals.needs_price} sin precio"
                )
                # Surface per-chain access problems (e.g. BSC needs a paid key).
                conn_warnings = getattr(connector, "warnings", [])
                if conn_warnings:
                    detail += " · avisos: " + " | ".join(conn_warnings[:4])
                wallet.sync_detail = detail
            except Exception as exc:  # surface the failure on the wallet row
                wallet.sync_status = "error"
                wallet.sync_detail = str(exc)[:300]
            session.add(wallet)
            session.commit()
    finally:
        with _lock:
            _running.discard(wallet_id)


# Kept for tests / synchronous one-shot use.
def sync_wallet(session: Session, wallet: Wallet) -> SyncResult:
    if not wallet.address:
        raise ValueError("La wallet no tiene dirección que sincronizar.")
    connector = get_connector(wallet.chain)
    if connector is None:
        raise ValueError(
            f"Aún no hay conector para '{wallet.chain.value if wallet.chain else '—'}'."
        )
    from .base import normalise_and_store

    transfers = connector.fetch_transfers(wallet.address)
    return normalise_and_store(session, wallet, transfers)
