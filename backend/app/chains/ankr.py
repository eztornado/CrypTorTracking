"""Ankr Advanced API connector (used for BSC, which Etherscan's free tier blocks).

Ankr is JSON-RPC, not Etherscan-shaped, so it gets its own reader:
  * ankr_getTokenTransfers      -> ERC-20 transfers (value already in human units)
  * ankr_getTransactionsByAddress -> native txs (value/gas in hex wei)

All pages of both methods are fetched and returned as one list, so a tx's legs
stay together for the normaliser's (chain, hash) grouping.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

import httpx

from ..config import settings
from ..models import Chain, Direction
from .base import ChainConnector, RawTransfer

ANKR_BASE = "https://rpc.ankr.com/multichain"
WEI = Decimal(10) ** 18

# Our Chain -> Ankr blockchain slug.
ANKR_SLUG = {
    Chain.BSC: "bsc",
    Chain.ETHEREUM: "eth",
    Chain.BASE: "base",
    Chain.POLYGON: "polygon",
    Chain.ARBITRUM: "arbitrum",
    Chain.OPTIMISM: "optimism",
    Chain.AVAX: "avalanche",
    Chain.LINEA: "linea",
}
NATIVE = {Chain.BSC: "BNB", Chain.AVAX: "AVAX", Chain.POLYGON: "POL"}


def _to_int(x) -> int:
    if x is None or x == "":
        return 0
    if isinstance(x, str):
        return int(x, 16) if x.startswith("0x") else int(x)
    return int(x)


def _ts(x) -> datetime:
    return datetime.fromtimestamp(_to_int(x), tz=timezone.utc)


class AnkrConnector(ChainConnector):
    def __init__(self, chain: Chain):
        self.chain = chain
        self.slug = ANKR_SLUG[chain]
        self.native = NATIVE.get(chain, "ETH")

    def _rpc(self, client: httpx.Client, method: str, params: dict) -> dict:
        if not settings.ankr_api_key:
            raise RuntimeError("Falta ANKR_API_KEY en backend/.env.")
        url = f"{ANKR_BASE}/{settings.ankr_api_key}"
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        for attempt in range(6):
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            body = resp.json()
            err = body.get("error")
            if err:
                msg = str(err.get("message", err))
                if "rate limit" in msg.lower() or err.get("code") == -32090:
                    m = re.search(r"retry in (\d+)", msg)
                    time.sleep(int(m.group(1)) + 1 if m else 6)
                    continue
                raise RuntimeError(f"Ankr error: {err}")
            return body.get("result", {})
        raise RuntimeError("Ankr: límite de peticiones persistente tras varios reintentos.")

    def fetch_transfers(self, address: str) -> list[RawTransfer]:
        addr = address.lower()
        out: list[RawTransfer] = []
        with httpx.Client(timeout=settings.http_timeout_seconds) as client:
            self._token_transfers(client, addr, out)
            self._native_txs(client, addr, out)
        return out

    def _token_transfers(self, client, addr, out):
        page_token: Optional[str] = None
        while True:
            params = {"blockchain": self.slug, "address": [addr], "pageSize": 100}
            if page_token:
                params["pageToken"] = page_token
            res = self._rpc(client, "ankr_getTokenTransfers", params)
            for t in res.get("transfers", []):
                amount = Decimal(str(t.get("value", "0") or "0"))
                if amount <= 0:
                    continue
                to_a = (t.get("toAddress") or "").lower()
                from_a = (t.get("fromAddress") or "").lower()
                if to_a == addr:
                    direction = Direction.IN
                elif from_a == addr:
                    direction = Direction.OUT
                else:
                    continue
                out.append(RawTransfer(
                    tx_hash=t.get("transactionHash"), when=_ts(t.get("timestamp")),
                    symbol=(t.get("tokenSymbol") or "UNKNOWN").strip() or "UNKNOWN",
                    amount=amount, contract=t.get("contractAddress"),
                    decimals=t.get("tokenDecimals"),
                    direction=direction, chain=self.chain,
                ))
            page_token = res.get("nextPageToken")
            if not page_token:
                break
            time.sleep(0.34)  # stay under Ankr's free-tier rate limit

    def _native_txs(self, client, addr, out):
        page_token: Optional[str] = None
        while True:
            params = {"blockchain": self.slug, "address": [addr], "pageSize": 100,
                      "descOrder": False}
            if page_token:
                params["pageToken"] = page_token
            res = self._rpc(client, "ankr_getTransactionsByAddress", params)
            for tx in res.get("transactions", []):
                h = tx.get("hash")
                if not h:
                    continue
                when = _ts(tx.get("timestamp"))
                is_sender = (tx.get("from") or "").lower() == addr
                value = Decimal(_to_int(tx.get("value"))) / WEI
                if value > 0 and str(tx.get("status", "0x1")) in ("0x1", "1", 1):
                    out.append(RawTransfer(
                        tx_hash=h, when=when, symbol=self.native, amount=value,
                        direction=Direction.OUT if is_sender else Direction.IN,
                        chain=self.chain,
                    ))
                if is_sender:
                    gas = Decimal(_to_int(tx.get("gasUsed")) * _to_int(tx.get("gasPrice"))) / WEI
                    if gas > 0:
                        out.append(RawTransfer(
                            tx_hash=h, when=when, symbol=self.native, amount=gas,
                            direction=Direction.OUT, is_fee=True, chain=self.chain,
                        ))
            page_token = res.get("nextPageToken")
            if not page_token:
                break
            time.sleep(0.34)  # stay under Ankr's free-tier rate limit
