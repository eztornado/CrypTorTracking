"""Sui connector via the public JSON-RPC fullnode.

Uses ``suix_queryTransactionBlocks`` with balance-change output, which already
nets each transaction into per-coin deltas for the address — exactly what the
normaliser needs. Coin decimals/symbols come from ``suix_getCoinMetadata``
(cached per coin type).
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

import httpx

from ..config import settings
from ..models import Chain, Direction
from .base import ChainConnector, RawTransfer


class SuiConnector(ChainConnector):
    chain = Chain.SUI

    def __init__(self):
        self._meta: dict[str, tuple[str, int]] = {}  # coinType -> (symbol, decimals)

    def _rpc(self, client: httpx.Client, method: str, params: list) -> dict:
        resp = client.post(settings.sui_rpc_url, json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
        })
        resp.raise_for_status()
        body = resp.json()
        if "error" in body:
            raise RuntimeError(f"Sui RPC error: {body['error']}")
        return body.get("result", {})

    def _coin_meta(self, client: httpx.Client, coin_type: str) -> tuple[str, int]:
        if coin_type in self._meta:
            return self._meta[coin_type]
        symbol = coin_type.split("::")[-1]
        decimals = 9
        try:
            meta = self._rpc(client, "suix_getCoinMetadata", [coin_type])
            if meta:
                symbol = meta.get("symbol") or symbol
                decimals = int(meta.get("decimals", 9))
        except (httpx.HTTPError, RuntimeError, ValueError, TypeError):
            pass
        self._meta[coin_type] = (symbol, decimals)
        return symbol, decimals

    def _page_blocks(self, client: httpx.Client, address: str, role: str):
        """Yield one page of tx blocks at a time (sender or recipient role)."""
        filt = {"FromAddress": address} if role == "From" else {"ToAddress": address}
        cursor = None
        while True:
            result = self._rpc(client, "suix_queryTransactionBlocks", [
                {"filter": filt, "options": {"showBalanceChanges": True}},
                cursor, 50, False,
            ])
            yield result.get("data", [])
            if not result.get("hasNextPage"):
                break
            cursor = result.get("nextCursor")
            if cursor is None:
                break

    def _blocks_to_transfers(self, client, addr_lower, blocks) -> list[RawTransfer]:
        out: list[RawTransfer] = []
        for blk in blocks:
            digest = blk.get("digest")
            if not digest:
                continue
            ts_ms = blk.get("timestampMs")
            when = (
                datetime.fromtimestamp(int(ts_ms) / 1000, tz=timezone.utc)
                if ts_ms else datetime.now(timezone.utc)
            )
            for ch in blk.get("balanceChanges", []):
                owner = ch.get("owner", {})
                owner_addr = owner.get("AddressOwner") if isinstance(owner, dict) else None
                if not owner_addr or owner_addr.lower() != addr_lower:
                    continue
                raw = Decimal(str(ch.get("amount", "0")))
                if raw == 0:
                    continue
                coin_type = ch.get("coinType", "")
                symbol, decimals = self._coin_meta(client, coin_type)
                amount = raw / (Decimal(10) ** decimals)
                out.append(RawTransfer(
                    tx_hash=digest, when=when, symbol=symbol, amount=abs(amount),
                    direction=Direction.IN if amount > 0 else Direction.OUT,
                    contract=coin_type, decimals=decimals,
                ))
        return out

    def iter_transfer_batches(self, address: str):
        """Stream one page (≤50 tx blocks) at a time. Each block carries all of
        its balance changes, so per-page grouping stays correct."""
        addr_lower = address.lower()
        with httpx.Client(timeout=settings.http_timeout_seconds) as client:
            for role in ("From", "To"):
                for blocks in self._page_blocks(client, address, role):
                    if blocks:
                        yield self._blocks_to_transfers(client, addr_lower, blocks)

    def fetch_transfers(self, address: str) -> list[RawTransfer]:
        out: list[RawTransfer] = []
        for batch in self.iter_transfer_batches(address):
            out.extend(batch)
        return out
