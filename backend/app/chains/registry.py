"""Map a Chain to its connector implementation."""
from __future__ import annotations

from typing import Optional

from ..models import Chain
from .base import ChainConnector
from .evm import EvmConnector

EVM_CHAINS = {Chain.BSC, Chain.BASE, Chain.LINEA, Chain.HYPE}


def get_connector(chain: Optional[Chain]) -> Optional[ChainConnector]:
    if chain in EVM_CHAINS:
        return EvmConnector(chain)
    # Solana / Sui / Hedera connectors are added next (validated against real data).
    return None
