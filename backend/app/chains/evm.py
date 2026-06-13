"""EVM connectors over Etherscan-compatible APIs (Etherscan v2, Blockscout,
Routescan).

One address is the same across every EVM chain, but free data access differs:

* Etherscan v2 free key  -> ETHEREUM, LINEA, ARBITRUM, POLYGON (and more)
* Blockscout (keyless)   -> BASE, OPTIMISM
* Routescan (keyless)    -> AVAX
* BSC                    -> Etherscan v2 paid plan only (surfaced as a warning)

``MultiEvmConnector`` scans all of them for an address and tags every transfer
with the chain it actually happened on. Errors per chain are collected (not
swallowed) so the UI can tell you, e.g., that BSC needs a paid key.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

import httpx

from ..config import settings
from ..models import Chain, Direction
from .base import ChainConnector, RawTransfer

ETHERSCAN_V2 = "https://api.etherscan.io/v2/api"
WEI = Decimal(10) ** 18


@dataclass
class EvmProvider:
    chain: Chain
    base_url: str
    native: str = "ETH"
    chainid: Optional[int] = None   # sent as a query param (Etherscan v2 only)
    use_apikey: bool = False


def _blockscout(chain: Chain, host: str, native: str) -> EvmProvider:
    return EvmProvider(chain, f"https://{host}/api", native=native)


def evm_provider(chain: Chain) -> Optional[EvmProvider]:
    """Return the best free data provider for an EVM chain, or None."""
    es = lambda c, cid, nat="ETH": EvmProvider(c, ETHERSCAN_V2, nat, cid, True)  # noqa: E731
    table = {
        Chain.ETHEREUM: es(Chain.ETHEREUM, 1),
        Chain.LINEA: es(Chain.LINEA, 59144),
        Chain.ARBITRUM: es(Chain.ARBITRUM, 42161),
        Chain.POLYGON: es(Chain.POLYGON, 137, "POL"),
        Chain.BSC: es(Chain.BSC, 56, "BNB"),  # free key rejects -> surfaced as warning
        Chain.BASE: _blockscout(Chain.BASE, "base.blockscout.com", "ETH"),
        Chain.OPTIMISM: _blockscout(Chain.OPTIMISM, "optimism.blockscout.com", "ETH"),
        Chain.AVAX: EvmProvider(
            Chain.AVAX,
            "https://api.routescan.io/v2/network/mainnet/evm/43114/etherscan/api",
            native="AVAX",
        ),
    }
    if chain == Chain.HYPE and settings.hyperevm_explorer_base:
        return EvmProvider(Chain.HYPE, settings.hyperevm_explorer_base.rstrip("/") + "/api",
                           native="HYPE")
    return table.get(chain)


# Chains scanned for any EVM address.
EVM_SCAN_CHAINS = [
    Chain.ETHEREUM, Chain.LINEA, Chain.ARBITRUM, Chain.POLYGON,
    Chain.BASE, Chain.OPTIMISM, Chain.AVAX, Chain.BSC,
]


class _ProviderError(RuntimeError):
    pass


class EvmConnector(ChainConnector):
    """Single-chain Etherscan-compatible reader."""

    def __init__(self, provider: EvmProvider):
        self.provider = provider
        self.chain = provider.chain
        self.native = provider.native

    def _params(self, action: str, address: str, **extra) -> dict:
        p = {
            "module": "account", "action": action, "address": address,
            "startblock": 0, "endblock": 99999999, "sort": "asc", **extra,
        }
        if self.provider.chainid is not None:
            p["chainid"] = self.provider.chainid
        if self.provider.use_apikey:
            p["apikey"] = settings.etherscan_api_key or ""
        return p

    def _fetch_action(self, client: httpx.Client, action: str, address: str) -> list[dict]:
        rows: list[dict] = []
        page, offset = 1, 1000
        while True:
            resp = client.get(self.provider.base_url,
                              params=self._params(action, address, page=page, offset=offset))
            resp.raise_for_status()
            data = resp.json()
            result = data.get("result")
            if data.get("status") == "0":
                msg = (data.get("message") or "").lower()
                rstr = result if isinstance(result, str) else ""
                low = rstr.lower()
                if "no transactions" in msg or "no records" in msg or "no transactions" in low:
                    break
                if "rate limit" in low or "max calls" in low or "max rate" in low:
                    time.sleep(0.6)
                    continue
                if rstr:  # genuine error (not supported / deprecated / bad key)
                    raise _ProviderError(rstr)
                break
            if not isinstance(result, list) or not result:
                break
            rows.extend(result)
            if len(result) < offset:
                break
            page += 1
            time.sleep(0.22)
        return rows

    def _action_safe(self, client, action, address, out, builder) -> None:
        """Run one action; tolerate explorers that don't implement it or that
        return rows with different field shapes."""
        try:
            rows = self._fetch_action(client, action, address)
        except _ProviderError:
            raise  # chain-level access error: let the multi-connector record it
        except httpx.HTTPError:
            return  # action not supported by this explorer -> skip
        for r in rows:
            try:
                builder(r, out)
            except (KeyError, ValueError, TypeError):
                continue  # skip a malformed row, keep the rest

    def fetch_transfers(self, address: str) -> list[RawTransfer]:
        addr = address.lower()
        out: list[RawTransfer] = []
        with httpx.Client(timeout=settings.http_timeout_seconds) as client:
            self._action_safe(client, "txlist", addr, out, lambda r, o: self._native(addr, r, o))
            self._action_safe(client, "txlistinternal", addr, out, lambda r, o: self._internal(addr, r, o))
            self._action_safe(client, "tokentx", addr, out, lambda r, o: self._erc20(addr, r, o))
            self._action_safe(client, "tokennfttx", addr, out, lambda r, o: self._nft(addr, r, o))
            self._action_safe(client, "token1155tx", addr, out, lambda r, o: self._nft(addr, r, o))
        return out

    @staticmethod
    def _ts(row: dict) -> datetime:
        return datetime.fromtimestamp(int(row.get("timeStamp") or 0), tz=timezone.utc)

    def _native(self, addr, r, out):
        h = r.get("hash")
        if not h:
            return
        value = Decimal(r.get("value", "0") or "0") / WEI
        is_sender = (r.get("from", "").lower() == addr)
        if value > 0 and r.get("isError", "0") in ("0", None, ""):
            out.append(RawTransfer(
                tx_hash=h, when=self._ts(r), symbol=self.native, amount=value,
                direction=Direction.OUT if is_sender else Direction.IN,
                counterparty=(r.get("to") if is_sender else r.get("from")),
            ))
        if is_sender:
            gas = Decimal(r.get("gasUsed", "0") or "0") * Decimal(r.get("gasPrice", "0") or "0") / WEI
            if gas > 0:
                out.append(RawTransfer(
                    tx_hash=h, when=self._ts(r), symbol=self.native, amount=gas,
                    direction=Direction.OUT, is_fee=True,
                ))

    def _internal(self, addr, r, out):
        h = r.get("hash") or r.get("transactionHash")
        if not h:
            return
        value = Decimal(r.get("value", "0") or "0") / WEI
        if value <= 0 or r.get("isError", "0") not in ("0", None, ""):
            return
        is_sender = (r.get("from", "").lower() == addr)
        out.append(RawTransfer(
            tx_hash=h, when=self._ts(r), symbol=self.native, amount=value,
            direction=Direction.OUT if is_sender else Direction.IN,
            counterparty=(r.get("to") if is_sender else r.get("from")),
        ))

    def _erc20(self, addr, r, out):
        h = r.get("hash")
        if not h:
            return
        decimals = int(r.get("tokenDecimal") or 18)
        value = Decimal(r.get("value", "0") or "0") / (Decimal(10) ** decimals)
        if value <= 0:
            return
        is_sender = (r.get("from", "").lower() == addr)
        out.append(RawTransfer(
            tx_hash=h, when=self._ts(r),
            symbol=(r.get("tokenSymbol") or "UNKNOWN").strip() or "UNKNOWN",
            amount=value, contract=r.get("contractAddress"), decimals=decimals,
            direction=Direction.OUT if is_sender else Direction.IN,
            counterparty=(r.get("to") if is_sender else r.get("from")),
        ))

    def _nft(self, addr, r, out):
        h = r.get("hash")
        if not h:
            return
        is_sender = (r.get("from", "").lower() == addr)
        qty = Decimal(r.get("tokenValue", "1") or "1")
        out.append(RawTransfer(
            tx_hash=h, when=self._ts(r),
            symbol=(r.get("tokenSymbol") or "NFT").strip() or "NFT",
            amount=qty, contract=r.get("contractAddress"),
            direction=Direction.OUT if is_sender else Direction.IN,
            is_nft=True, token_id=str(r.get("tokenID") or r.get("tokenId") or ""),
            counterparty=(r.get("to") if is_sender else r.get("from")),
        ))


class MultiEvmConnector(ChainConnector):
    """Scan one address across every supported EVM chain."""

    chain = None  # type: ignore[assignment]

    def __init__(self, chains: list[Chain] = None):
        self.chains = chains or EVM_SCAN_CHAINS
        self.warnings: list[str] = []

    def iter_transfer_batches(self, address: str):
        for chain in self.chains:
            conn = self._connector_for(chain)
            if conn is None:
                continue
            try:
                transfers = conn.fetch_transfers(address)
            except _ProviderError as exc:
                self.warnings.append(f"{chain.value}: {exc}")
                continue
            except (httpx.HTTPError, RuntimeError) as exc:
                self.warnings.append(f"{chain.value}: {str(exc)[:90]}")
                continue
            for t in transfers:
                t.chain = chain
            if transfers:
                yield transfers

    @staticmethod
    def _connector_for(chain: Chain):
        # BSC: Etherscan free tier blocks it -> use Ankr if a key is configured.
        if chain == Chain.BSC and settings.ankr_api_key:
            from .ankr import AnkrConnector
            return AnkrConnector(chain)
        provider = evm_provider(chain)
        return EvmConnector(provider) if provider else None

    def fetch_transfers(self, address: str) -> list[RawTransfer]:
        out: list[RawTransfer] = []
        for batch in self.iter_transfer_batches(address):
            out.extend(batch)
        return out
