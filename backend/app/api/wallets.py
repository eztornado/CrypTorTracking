"""Wallet CRUD + sync status."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, func, select

from ..db import get_session
from ..models import Chain, Movement, Transaction, Wallet, WalletKind

router = APIRouter(prefix="/api/wallets", tags=["wallets"])


class WalletCreate(BaseModel):
    label: str
    address: Optional[str] = None
    chain: Optional[Chain] = None
    kind: WalletKind = WalletKind.ONCHAIN


class WalletOut(BaseModel):
    id: int
    label: str
    address: Optional[str]
    chain: Optional[Chain]
    kind: WalletKind
    last_synced_at: Optional[datetime]
    tx_count: int


@router.get("", response_model=list[WalletOut])
def list_wallets(session: Session = Depends(get_session)) -> list[WalletOut]:
    wallets = session.exec(select(Wallet).order_by(Wallet.id)).all()
    counts = dict(
        session.exec(
            select(Transaction.wallet_id, func.count(Transaction.id)).group_by(
                Transaction.wallet_id
            )
        ).all()
    )
    return [
        WalletOut(
            id=w.id, label=w.label, address=w.address, chain=w.chain, kind=w.kind,
            last_synced_at=w.last_synced_at, tx_count=counts.get(w.id, 0),
        )
        for w in wallets
    ]


@router.post("", response_model=WalletOut)
def create_wallet(body: WalletCreate, session: Session = Depends(get_session)) -> WalletOut:
    if body.address:
        existing = session.exec(
            select(Wallet).where(Wallet.address == body.address, Wallet.chain == body.chain)
        ).first()
        if existing:
            raise HTTPException(409, "Ya existe una wallet con esa dirección y cadena.")
    w = Wallet(label=body.label, address=body.address, chain=body.chain, kind=body.kind)
    session.add(w)
    session.commit()
    session.refresh(w)
    return WalletOut(
        id=w.id, label=w.label, address=w.address, chain=w.chain, kind=w.kind,
        last_synced_at=w.last_synced_at, tx_count=0,
    )


@router.post("/{wallet_id}/sync")
def sync_wallet_endpoint(wallet_id: int, session: Session = Depends(get_session)) -> dict:
    """Pull on-chain transfers for the wallet and normalise them into ledger rows."""
    from ..chains.sync import sync_wallet

    w = session.get(Wallet, wallet_id)
    if not w:
        raise HTTPException(404, "Wallet no encontrada.")
    try:
        result = sync_wallet(session, w)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "wallet_id": wallet_id,
        "new_transactions": result.new_transactions,
        "new_movements": result.new_movements,
        "skipped_existing": result.skipped_existing,
        "needs_price": result.needs_price,
        "warnings": result.warnings,
    }


@router.delete("/{wallet_id}")
def delete_wallet(wallet_id: int, session: Session = Depends(get_session)) -> dict:
    w = session.get(Wallet, wallet_id)
    if not w:
        raise HTTPException(404, "Wallet no encontrada.")
    # Remove the wallet's transactions (and their movements via cascade).
    txs = session.exec(select(Transaction).where(Transaction.wallet_id == wallet_id)).all()
    for tx in txs:
        session.delete(tx)
    session.delete(w)
    session.commit()
    return {"deleted": wallet_id, "transactions_removed": len(txs)}
