"""Canonical data model.

Everything — Binance imports and every on-chain connector — normalises into
this shape:

    Transaction (one ledger event) --< Movement (per-asset leg: IN / OUT / FEE)

The FIFO engine and the Spanish tax report read exclusively from Movements, so
any new data source only has to produce Transactions + Movements correctly.
"""
import enum
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, DateTime, String, UniqueConstraint
from sqlalchemy.types import TypeDecorator
from sqlmodel import Field, Relationship, SQLModel


class DecimalText(TypeDecorator):
    """Store Decimal as exact TEXT.

    SQLite's NUMERIC affinity silently rounds values through float (18.8 ->
    18.800000000000000711), which is unacceptable for crypto quantities and tax
    figures. Persisting the canonical string keeps every digit exact.
    """

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return format(Decimal(value), "f")  # plain decimal string, no sci notation

    def process_result_value(self, value, dialect):
        if value is None or value == "":
            return None
        return Decimal(value)


# Exact-decimal columns for quantities and money alike.
AMOUNT = lambda: Column(DecimalText)          # noqa: E731
MONEY = lambda: Column(DecimalText)           # noqa: E731


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Enumerations
# --------------------------------------------------------------------------- #
class Chain(str, enum.Enum):
    # EVM family
    ETHEREUM = "ethereum"
    BSC = "bsc"
    BASE = "base"
    LINEA = "linea"
    ARBITRUM = "arbitrum"
    POLYGON = "polygon"
    OPTIMISM = "optimism"
    AVAX = "avax"
    HYPE = "hype"          # HyperEVM
    # Non-EVM
    SOLANA = "solana"
    SUI = "sui"
    HEDERA = "hedera"
    BINANCE = "binance"    # CEX (off-chain ledger)
    MANUAL = "manual"


class WalletKind(str, enum.Enum):
    ONCHAIN = "onchain"
    EXCHANGE = "exchange"
    MANUAL = "manual"


class Direction(str, enum.Enum):
    IN = "in"
    OUT = "out"
    FEE = "fee"


class TxType(str, enum.Enum):
    """Mirrors CoinTracking's transaction semantics so the report can classify."""
    # Capital-gains relevant
    TRADE = "trade"              # crypto<->crypto or crypto<->fiat (permuta = disposal)
    DEPOSIT = "deposit"          # external coins arriving (acquisition if no prior lot)
    WITHDRAWAL = "withdrawal"    # coins leaving to an external party
    TRANSFER = "transfer"        # movement between OWN wallets (tax-neutral in global FIFO)
    SPEND = "spend"              # paying for goods/services (disposal)
    # Income (rendimientos / general income)
    STAKING = "staking"
    LIQUIDITY_REWARD = "liquidity_reward"
    AIRDROP = "airdrop"
    INTEREST = "interest"
    LENDING = "lending"
    DIVIDEND = "dividend"
    REWARD = "reward"            # bonus / rewards
    MASTERNODE = "masternode"
    MINING = "mining"            # non-commercial mining
    INCOME = "income"            # generic taxable income
    # Non-taxable income
    AIRDROP_NONTAXABLE = "airdrop_nontaxable"
    INCOME_NONTAXABLE = "income_nontaxable"
    # Other movements
    GIFT_IN = "gift_in"
    GIFT_OUT = "gift_out"
    LOST = "lost"
    STOLEN = "stolen"
    MINING_COMMERCIAL = "mining_commercial"
    MINTING = "minting"
    FEE = "fee"                  # standalone fee


# --------------------------------------------------------------------------- #
# Core tables
# --------------------------------------------------------------------------- #
class Wallet(SQLModel, table=True):
    __tablename__ = "wallets"

    id: Optional[int] = Field(default=None, primary_key=True)
    label: str
    address: Optional[str] = Field(default=None, index=True)
    chain: Optional[Chain] = Field(default=None)
    kind: WalletKind = Field(default=WalletKind.ONCHAIN)
    last_synced_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )
    # Background sync state: idle | running | done | error
    sync_status: str = Field(default="idle")
    sync_detail: Optional[str] = None
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True))
    )

    transactions: list["Transaction"] = Relationship(back_populates="wallet")


class Asset(SQLModel, table=True):
    """A concrete token instance. FIFO pools by ``fifo_key`` (defaults to symbol)."""
    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("chain", "contract_address", "symbol", name="uq_asset"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    symbol: str = Field(index=True)
    name: Optional[str] = None
    chain: Optional[Chain] = None
    contract_address: Optional[str] = Field(default=None, index=True)
    decimals: Optional[int] = None
    coingecko_id: Optional[str] = None
    is_fiat: bool = Field(default=False)
    is_nft: bool = Field(default=False)
    # Pool key for FIFO — same key = same homogeneous asset. Defaults to symbol.
    fifo_key: str = Field(index=True, default="")
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True))
    )


class Transaction(SQLModel, table=True):
    __tablename__ = "transactions"

    id: Optional[int] = Field(default=None, primary_key=True)
    datetime_utc: datetime = Field(
        sa_column=Column(DateTime(timezone=True), index=True, nullable=False)
    )
    type: TxType = Field(default=TxType.TRADE)
    wallet_id: Optional[int] = Field(default=None, foreign_key="wallets.id", index=True)
    source: str = Field(default="manual")          # 'binance', 'bsc', 'solana', ...
    tx_hash: Optional[str] = Field(default=None, index=True)
    external_id: Optional[str] = Field(default=None, index=True)  # dedup key
    counterparty: Optional[str] = None
    notes: Optional[str] = None
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True))
    )

    wallet: Optional[Wallet] = Relationship(back_populates="transactions")
    movements: list["Movement"] = Relationship(
        back_populates="transaction",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )


class Movement(SQLModel, table=True):
    """One asset delta inside a Transaction. ``amount`` is always positive."""
    __tablename__ = "movements"

    id: Optional[int] = Field(default=None, primary_key=True)
    transaction_id: int = Field(foreign_key="transactions.id", index=True)
    direction: Direction
    asset_id: int = Field(foreign_key="assets.id", index=True)
    amount: Decimal = Field(sa_column=AMOUNT())
    # EUR valuation of the whole leg. Filled by the pricing service or by hand.
    value_eur: Optional[Decimal] = Field(default=None, sa_column=MONEY())
    price_eur: Optional[Decimal] = Field(default=None, sa_column=MONEY())
    price_source: Optional[str] = None       # 'binance_eur','defillama','geckoterminal','manual'
    price_is_manual: bool = Field(default=False)
    needs_price: bool = Field(default=False, index=True)  # true when valuation missing

    transaction: Optional[Transaction] = Relationship(back_populates="movements")
    asset: Optional[Asset] = Relationship()


class PriceCache(SQLModel, table=True):
    """Cached historical price for an asset on a given day (UTC)."""
    __tablename__ = "price_cache"
    __table_args__ = (UniqueConstraint("cache_key", "day", name="uq_price"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    cache_key: str = Field(index=True)       # e.g. 'defillama:bsc:0x..' / 'cg:bitcoin'
    day: date = Field(index=True)
    price_usd: Optional[Decimal] = Field(default=None, sa_column=MONEY())
    price_eur: Optional[Decimal] = Field(default=None, sa_column=MONEY())
    source: str = "unknown"
    fetched_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True))
    )


class PriceOverride(SQLModel, table=True):
    """Manual EUR price for an asset on a day, reused across movements."""
    __tablename__ = "price_overrides"
    __table_args__ = (UniqueConstraint("asset_id", "day", name="uq_override"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="assets.id", index=True)
    day: date = Field(index=True)
    price_eur: Decimal = Field(sa_column=MONEY())
    note: Optional[str] = None
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True))
    )
