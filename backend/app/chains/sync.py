"""Drive a wallet sync through its chain connector."""
from __future__ import annotations

from sqlmodel import Session

from ..models import Wallet
from .base import SyncResult
from .registry import get_connector


def sync_wallet(session: Session, wallet: Wallet) -> SyncResult:
    if not wallet.address:
        raise ValueError("La wallet no tiene dirección que sincronizar.")
    connector = get_connector(wallet.chain)
    if connector is None:
        raise ValueError(
            f"Aún no hay conector para la cadena '{wallet.chain.value if wallet.chain else '—'}'."
        )
    from .base import normalise_and_store

    transfers = connector.fetch_transfers(wallet.address)
    return normalise_and_store(session, wallet, transfers)
