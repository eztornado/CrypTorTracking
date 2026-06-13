"""Map a Chain to its connector implementation."""
from __future__ import annotations

from typing import Optional

from ..models import Chain
from .base import ChainConnector
from .evm import EvmConnector
from .solana import SolanaConnector
from .sui import SuiConnector

EVM_CHAINS = {Chain.BSC, Chain.BASE, Chain.LINEA, Chain.HYPE}


def get_connector(chain: Optional[Chain]) -> Optional[ChainConnector]:
    if chain in EVM_CHAINS:
        return EvmConnector(chain)
    if chain == Chain.SUI:
        return SuiConnector()
    if chain == Chain.SOLANA:
        return SolanaConnector()
    # Hedera connector added later (deferred by the user).
    return None
