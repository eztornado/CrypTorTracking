"""EVM connector via the Etherscan v2 multichain API (one key, many chains).

Covers BSC, BASE and LINEA through a single endpoint. HyperEVM (HYPE) has no
Etherscan v2 coverage yet; if you set HYPEREVM_EXPLORER_BASE to a Blockscout-style
API it is queried with the same account actions.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

import httpx

from ..config import settings
from ..models import Chain, Direction
from .base import ChainConnector, RawTransfer

ETHERSCAN_V2 = "https://api.etherscan.io/v2/api"

CHAIN_ID = {Chain.BSC: 56, Chain.BASE: 8453, Chain.LINEA: 59144}
NATIVE_SYMBOL = {
    Chain.BSC: "BNB", Chain.BASE: "ETH", Chain.LINEA: "ETH", Chain.HYPE: "HYPE",
}
WEI = Decimal(10) ** 18


class EvmConnector(ChainConnector):
    def __init__(self, chain: Chain):
        self.chain = chain
        self.native = NATIVE_SYMBOL.get(chain, "ETH")

    # --- HTTP plumbing ---------------------------------------------------- #
    def _params(self, action: str, address: str, **extra) -> dict:
        p = {
            "module": "account", "action": action, "address": address,
            "startblock": 0, "endblock": 99999999, "sort": "asc",
            "apikey": settings.etherscan_api_key or "",
            **extra,
        }
        if self.chain in CHAIN_ID:
            p["chainid"] = CHAIN_ID[self.chain]
        return p

    def _base_url(self) -> str:
        if self.chain in CHAIN_ID:
            return ETHERSCAN_V2
        # HyperEVM via configured Blockscout-style explorer.
        return settings.hyperevm_explorer_base.rstrip("/") + "/api"

    def _fetch_action(self, client: httpx.Client, action: str, address: str) -> list[dict]:
        """Page through an account action (Etherscan caps at 10k rows/page)."""
        rows: list[dict] = []
        page, offset = 1, 1000
        while True:
            params = self._params(action, address, page=page, offset=offset)
            resp = client.get(self._base_url(), params=params)
            resp.raise_for_status()
            data = resp.json()
            result = data.get("result")
            if data.get("status") == "0":
                msg = (data.get("message") or "").lower()
                if "no transactions" in msg or "no records" in msg:
                    break
                if isinstance(result, str):  # rate-limit / error string
                    time.sleep(0.5)
                    if "rate limit" in result.lower():
                        continue
                    break
            if not isinstance(result, list) or not result:
                break
            rows.extend(result)
            if len(result) < offset:
                break
            page += 1
            time.sleep(0.22)  # stay under 5 req/s on the free tier
        return rows

    # --- transfers -------------------------------------------------------- #
    def fetch_transfers(self, address: str) -> list[RawTransfer]:
        addr = address.lower()
        out: list[RawTransfer] = []
        with httpx.Client(timeout=settings.http_timeout_seconds) as client:
            self._native(client, addr, out)
            self._internal(client, addr, out)
            self._erc20(client, addr, out)
            self._nft(client, addr, out)
        return out

    @staticmethod
    def _ts(row: dict) -> datetime:
        return datetime.fromtimestamp(int(row["timeStamp"]), tz=timezone.utc)

    def _native(self, client, addr, out):
        for r in self._fetch_action(client, "txlist", addr):
            value = Decimal(r.get("value", "0")) / WEI
            is_sender = (r.get("from", "").lower() == addr)
            if value > 0 and r.get("isError", "0") == "0":
                out.append(RawTransfer(
                    tx_hash=r["hash"], when=self._ts(r), symbol=self.native,
                    amount=value,
                    direction=Direction.OUT if is_sender else Direction.IN,
                    counterparty=(r.get("to") if is_sender else r.get("from")),
                ))
            if is_sender:  # gas fee, regardless of value
                gas = Decimal(r.get("gasUsed", "0")) * Decimal(r.get("gasPrice", "0")) / WEI
                if gas > 0:
                    out.append(RawTransfer(
                        tx_hash=r["hash"], when=self._ts(r), symbol=self.native,
                        amount=gas, direction=Direction.OUT, is_fee=True,
                    ))

    def _internal(self, client, addr, out):
        for r in self._fetch_action(client, "txlistinternal", addr):
            value = Decimal(r.get("value", "0")) / WEI
            if value <= 0 or r.get("isError", "0") != "0":
                continue
            is_sender = (r.get("from", "").lower() == addr)
            out.append(RawTransfer(
                tx_hash=r["hash"], when=self._ts(r), symbol=self.native, amount=value,
                direction=Direction.OUT if is_sender else Direction.IN,
                counterparty=(r.get("to") if is_sender else r.get("from")),
            ))

    def _erc20(self, client, addr, out):
        for r in self._fetch_action(client, "tokentx", addr):
            decimals = int(r.get("tokenDecimal") or 18)
            value = Decimal(r.get("value", "0")) / (Decimal(10) ** decimals)
            if value <= 0:
                continue
            is_sender = (r.get("from", "").lower() == addr)
            out.append(RawTransfer(
                tx_hash=r["hash"], when=self._ts(r),
                symbol=(r.get("tokenSymbol") or "UNKNOWN").strip() or "UNKNOWN",
                amount=value, contract=r.get("contractAddress"), decimals=decimals,
                direction=Direction.OUT if is_sender else Direction.IN,
                counterparty=(r.get("to") if is_sender else r.get("from")),
            ))

    def _nft(self, client, addr, out):
        for action in ("tokennfttx", "token1155tx"):
            for r in self._fetch_action(client, action, addr):
                is_sender = (r.get("from", "").lower() == addr)
                qty = Decimal(r.get("tokenValue", "1") or "1")
                out.append(RawTransfer(
                    tx_hash=r["hash"], when=self._ts(r),
                    symbol=(r.get("tokenSymbol") or "NFT").strip() or "NFT",
                    amount=qty, contract=r.get("contractAddress"),
                    direction=Direction.OUT if is_sender else Direction.IN,
                    is_nft=True, token_id=str(r.get("tokenID") or r.get("tokenId") or ""),
                    counterparty=(r.get("to") if is_sender else r.get("from")),
                ))
