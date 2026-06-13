"""Map a Chain to its connector implementation."""
from __future__ import annotations

from typing import Optional

from ..models import Chain
from .base import ChainConnector
from .evm import EvmConnector, MultiEvmConnector, evm_provider
from .hedera import HederaConnector
from .solana import SolanaConnector
from .sui import SuiConnector

# An EVM address is the same on every EVM chain, so any EVM wallet scans them all.
EVM_CHAINS = {
    Chain.ETHEREUM, Chain.BSC, Chain.BASE, Chain.LINEA,
    Chain.ARBITRUM, Chain.POLYGON, Chain.OPTIMISM, Chain.AVAX,
}


def get_connector(chain: Optional[Chain]) -> Optional[ChainConnector]:
    if chain in EVM_CHAINS:
        return MultiEvmConnector()
    if chain == Chain.HYPE:
        provider = evm_provider(Chain.HYPE)
        return EvmConnector(provider) if provider else None
    if chain == Chain.SUI:
        return SuiConnector()
    if chain == Chain.SOLANA:
        return SolanaConnector()
    if chain == Chain.HEDERA:
        return HederaConnector()
    return None
