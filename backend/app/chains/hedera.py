"""Hedera connector via the public mirror node REST API (no key).

Hedera transactions carry ``transfers`` (HBAR, in tinybars = 1e-8 HBAR) and
``token_transfers`` (HTS tokens, base units). We net each per our account and
emit one movement per asset per transaction. Token decimals/symbols come from
``/tokens/{id}`` (cached).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

import httpx

from ..config import settings
from ..models import Chain, Direction
from .base import ChainConnector, RawTransfer

TINYBAR = Decimal(10) ** 8


class HederaConnector(ChainConnector):
    chain = Chain.HEDERA

    def __init__(self):
        self._token_meta: dict[str, tuple[str, int]] = {}

    def _token(self, client: httpx.Client, token_id: str) -> tuple[str, int]:
        if token_id in self._token_meta:
            return self._token_meta[token_id]
        symbol, decimals = token_id, 0
        try:
            r = client.get(f"{settings.hedera_mirror_base}/api/v1/tokens/{token_id}")
            if r.status_code == 200:
                d = r.json()
                symbol = d.get("symbol") or token_id
                decimals = int(d.get("decimals") or 0)
        except (httpx.HTTPError, ValueError, TypeError):
            pass
        self._token_meta[token_id] = (symbol, decimals)
        return symbol, decimals

    @staticmethod
    def _when(ts: str) -> datetime:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc)

    def iter_transfer_batches(self, address: str):
        """Stream one mirror-node page (≤100 txs) at a time."""
        with httpx.Client(timeout=settings.http_timeout_seconds) as client:
            path = "/api/v1/transactions"
            params = {"account.id": address, "limit": 100, "order": "asc"}
            url = f"{settings.hedera_mirror_base}{path}"
            while url:
                r = client.get(url, params=params)
                r.raise_for_status()
                body = r.json()
                transfers = self._page_to_transfers(client, address, body.get("transactions", []))
                if transfers:
                    yield transfers
                nxt = (body.get("links") or {}).get("next")
                url = f"{settings.hedera_mirror_base}{nxt}" if nxt else None
                params = None  # the `next` link already encodes params

    def _page_to_transfers(self, client, address, txs) -> list[RawTransfer]:
        out: list[RawTransfer] = []
        for tx in txs:
            tx_id = tx.get("transaction_id")
            if not tx_id:
                continue
            when = self._when(tx.get("consensus_timestamp", "0"))

            # Net HBAR delta for our account (includes any fee paid).
            hbar = sum(
                (Decimal(t.get("amount", 0)) for t in tx.get("transfers", [])
                 if t.get("account") == address),
                Decimal(0),
            )
            if hbar != 0:
                amt = abs(hbar) / TINYBAR
                out.append(RawTransfer(
                    tx_hash=tx_id, when=when, symbol="HBAR", amount=amt,
                    direction=Direction.IN if hbar > 0 else Direction.OUT,
                ))

            # Net per-token deltas.
            per_token: dict[str, Decimal] = defaultdict(Decimal)
            for t in tx.get("token_transfers", []):
                if t.get("account") == address:
                    per_token[t.get("token_id")] += Decimal(t.get("amount", 0))
            for token_id, raw in per_token.items():
                if raw == 0 or not token_id:
                    continue
                symbol, decimals = self._token(client, token_id)
                amt = abs(raw) / (Decimal(10) ** decimals)
                out.append(RawTransfer(
                    tx_hash=tx_id, when=when, symbol=symbol, amount=amt,
                    contract=token_id, decimals=decimals,
                    direction=Direction.IN if raw > 0 else Direction.OUT,
                ))
        return out

    def fetch_transfers(self, address: str) -> list[RawTransfer]:
        out: list[RawTransfer] = []
        for batch in self.iter_transfer_batches(address):
            out.extend(batch)
        return out
