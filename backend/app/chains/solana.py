"""Solana connector via the Helius parsed-transaction API.

Active Solana wallets (lots of memecoin swaps) are impractical over the public
RPC — thousands of getTransaction calls, heavy rate limiting. Helius returns
already-parsed token/native transfers and works on its free tier.

Token symbols are resolved from the Jupiter token list (mint -> symbol), cached
in-process; the mint address is kept as ``contract`` so DefiLlama can price it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

import httpx

from ..config import settings
from ..models import Chain, Direction
from .base import ChainConnector, RawTransfer

HELIUS_BASE = "https://api.helius.xyz/v0"
JUPITER_TOKENS = "https://token.jup.ag/all"
SOL_DECIMALS = 9
LAMPORTS = Decimal(10) ** SOL_DECIMALS
# Wrapped SOL: economically identical to native SOL. Helius reports BOTH the WSOL
# token transfer and the native SOL transfer for the same wrap/unwrap, which would
# double-count SOL. We skip WSOL and rely on the native SOL legs.
WSOL_MINT = "So11111111111111111111111111111111111111112"


def _q9(amount: Decimal) -> str:
    """Canonical amount key at SOL precision (so 5 and 5.0 compare equal)."""
    try:
        return format(amount.quantize(Decimal("1e-9")), "f")
    except Exception:
        return format(amount, "f")


class SolanaConnector(ChainConnector):
    chain = Chain.SOLANA

    def __init__(self):
        self._symbols: dict[str, tuple[str, int]] = {}  # mint -> (symbol, decimals)
        self._loaded = False

    def _load_token_list(self, client: httpx.Client) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            resp = client.get(JUPITER_TOKENS, timeout=30)
            resp.raise_for_status()
            for tok in resp.json():
                mint = tok.get("address")
                if mint:
                    self._symbols[mint] = (tok.get("symbol") or mint[:6], int(tok.get("decimals", 0)))
        except (httpx.HTTPError, ValueError, TypeError):
            pass  # symbols stay as mint prefixes; pricing still works by mint

    def _symbol_for(self, mint: str) -> str:
        return self._symbols.get(mint, (mint[:6].upper(), 0))[0]

    def _get(self, client: httpx.Client, address: str, before: Optional[str]) -> list[dict]:
        if not settings.helius_api_key:
            raise RuntimeError(
                "Falta HELIUS_API_KEY. Crea una clave gratis en helius.dev y añádela "
                "a backend/.env para sincronizar Solana."
            )
        params = {"api-key": settings.helius_api_key, "limit": 100}
        if before:
            params["before"] = before
        resp = client.get(f"{HELIUS_BASE}/addresses/{address}/transactions", params=params)
        if resp.status_code == 400:
            # Helius rejects malformed pubkeys (e.g. a lowercased base58 address).
            detail = ""
            try:
                detail = resp.json().get("error", "")
            except ValueError:
                detail = resp.text[:120]
            raise ValueError(
                f"Helius rechazó la dirección Solana ({detail}). Las direcciones "
                "Solana distinguen mayúsculas/minúsculas: reintrodúcela con el "
                "formato exacto (base58), no en minúsculas."
            )
        if resp.status_code == 401:
            raise ValueError("HELIUS_API_KEY inválida o sin permisos.")
        resp.raise_for_status()
        return resp.json()

    def iter_transfer_batches(self, address: str):
        """Stream one Helius page (≤100 txs) at a time. Each tx object holds all
        its transfers, so per-page grouping stays correct."""
        with httpx.Client(timeout=settings.http_timeout_seconds) as client:
            self._load_token_list(client)
            before: Optional[str] = None
            while True:
                page = self._get(client, address, before)
                if not page:
                    break
                transfers: list[RawTransfer] = []
                for tx in page:
                    self._parse_tx(tx, address, transfers)
                if transfers:
                    yield transfers
                before = page[-1].get("signature")
                if len(page) < 100:
                    break

    def fetch_transfers(self, address: str) -> list[RawTransfer]:
        out: list[RawTransfer] = []
        for batch in self.iter_transfer_batches(address):
            out.extend(batch)
        return out

    def _parse_tx(self, tx: dict, address: str, out: list[RawTransfer]) -> None:
        from collections import Counter

        sig = tx.get("signature")
        when = datetime.fromtimestamp(int(tx.get("timestamp", 0)), tz=timezone.utc)
        native_sol: Counter = Counter()   # (direction, amount) -> count of native legs
        wsol: list[tuple] = []            # (direction, amount) of WSOL token legs

        for tt in tx.get("tokenTransfers", []):
            mint = tt.get("mint")
            amount = Decimal(str(tt.get("tokenAmount", 0) or 0))
            if amount == 0 or not mint:
                continue
            if tt.get("toUserAccount") == address:
                direction = Direction.IN
            elif tt.get("fromUserAccount") == address:
                direction = Direction.OUT
            else:
                continue
            if mint == WSOL_MINT:
                wsol.append((direction, abs(amount)))   # decided after natives
            else:
                out.append(RawTransfer(
                    tx_hash=sig, when=when, symbol=self._symbol_for(mint),
                    amount=abs(amount), contract=mint, direction=direction,
                ))

        for nt in tx.get("nativeTransfers", []):
            lam = Decimal(str(nt.get("amount", 0) or 0))
            if lam == 0:
                continue
            amount = abs(lam / LAMPORTS)
            if nt.get("toUserAccount") == address:
                direction = Direction.IN
            elif nt.get("fromUserAccount") == address:
                direction = Direction.OUT
            else:
                continue
            native_sol[(direction, _q9(amount))] += 1
            out.append(RawTransfer(tx_hash=sig, when=when, symbol="SOL",
                                   amount=amount, direction=direction,
                                   decimals=SOL_DECIMALS))

        # Wrapped SOL == native SOL on wrap/unwrap. Keep a WSOL leg only if it has
        # NO matching native leg (so two genuine native sends aren't collapsed).
        for direction, amount in wsol:
            key = (direction, _q9(amount))
            if native_sol.get(key, 0) > 0:
                native_sol[key] -= 1   # consume the match -> drop this WSOL leg
            else:
                out.append(RawTransfer(tx_hash=sig, when=when, symbol="SOL",
                                       amount=amount, direction=direction,
                                       decimals=SOL_DECIMALS))

        # Network fee paid by this wallet.
        fee = Decimal(str(tx.get("fee", 0) or 0)) / LAMPORTS
        if fee > 0 and tx.get("feePayer") == address:
            out.append(RawTransfer(
                tx_hash=sig, when=when, symbol="SOL", amount=fee,
                direction=Direction.OUT, is_fee=True, decimals=SOL_DECIMALS,
            ))
