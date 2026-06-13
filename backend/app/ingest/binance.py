"""Binance "user operation detail" XLSX importer.

Export columns: User ID | Time(UTC) | Account | Operation | Coin | Change | Remark

The exporter writes inline strings (no sharedStrings), so we parse the sheet
XML directly — openpyxl also works but this keeps us dependency-light and exact.

Mapping notes
-------------
* "Binance Convert" emits two rows (a credit + a debit, ~1s apart). We pair them
  into a single TRADE. If one leg is EUR, that EUR amount IS the valuation, so we
  set value_eur on both legs and no price lookup is needed.
* Spot "Transaction Buy/Sold/Spend/Fee/Revenue" rows are grouped by timestamp.
* Deposits/Withdrawals of crypto have no fiat leg -> value_eur left empty
  (needs_price=True) for the pricing service or manual entry.
* Fiat (EUR) deposits/withdrawals are recorded but ignored by FIFO.
"""
from __future__ import annotations

import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

from sqlmodel import Session

from ..assets import get_or_create_asset
from ..models import Chain, Direction, Movement, Transaction, TxType, Wallet, WalletKind

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


@dataclass
class BinanceRow:
    time: datetime
    account: str
    operation: str
    coin: str
    change: Decimal
    remark: str


# Operation -> income TxType for single-leg credit operations.
_INCOME_OPS = {
    "staking rewards": TxType.STAKING,
    "staking purchase": TxType.STAKING,
    "simple earn flexible interest": TxType.INTEREST,
    "simple earn locked rewards": TxType.STAKING,
    "savings interest": TxType.INTEREST,
    "distribution": TxType.AIRDROP,
    "airdrop assitance": TxType.AIRDROP,
    "cash voucher distribution": TxType.REWARD,
    "commission rebate": TxType.REWARD,
    "referral commission": TxType.REWARD,
    "launchpool interest": TxType.STAKING,
}
# Operations that form spot trades (grouped by timestamp).
_TRADE_OPS = {
    "transaction buy", "transaction sold", "transaction spend", "transaction revenue",
    "transaction related", "buy", "sell", "transaction fee",
}


def _col_letter(ref: str) -> str:
    return "".join(c for c in ref if c.isalpha())


def parse_binance_xlsx(path: str | Path) -> list[BinanceRow]:
    """Parse the Binance export into typed rows (skips the header)."""
    with zipfile.ZipFile(path) as zf:
        # The export has a single sheet.
        sheet_name = next(n for n in zf.namelist() if n.startswith("xl/worksheets/"))
        xml = zf.read(sheet_name)

    root = ET.fromstring(xml)
    rows: list[BinanceRow] = []
    for ri, row in enumerate(root.iter(f"{_NS}row")):
        cells: dict[str, str] = {}
        for c in row.findall(f"{_NS}c"):
            col = _col_letter(c.get("r", ""))
            if c.get("t") == "inlineStr":
                val = "".join(t.text or "" for t in c.iter(f"{_NS}t"))
            else:
                v = c.find(f"{_NS}v")
                val = v.text if v is not None else ""
            cells[col] = (val or "").strip()
        if ri == 0:
            continue  # header
        if not cells.get("B"):
            continue
        rows.append(
            BinanceRow(
                time=datetime.strptime(cells["B"], "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                ),
                account=cells.get("C", ""),
                operation=cells.get("D", ""),
                coin=cells.get("E", ""),
                change=Decimal(cells.get("F", "0") or "0"),
                remark=cells.get("G", ""),
            )
        )
    rows.sort(key=lambda r: r.time)
    return rows


@dataclass
class ImportResult:
    transactions: int = 0
    movements: int = 0
    needs_price: int = 0
    skipped: int = 0
    warnings: list[str] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.warnings is None:
            self.warnings = []


def get_or_create_binance_wallet(session: Session) -> Wallet:
    from sqlmodel import select

    w = session.exec(
        select(Wallet).where(Wallet.chain == Chain.BINANCE)
    ).first()
    if w is None:
        w = Wallet(label="Binance", chain=Chain.BINANCE, kind=WalletKind.EXCHANGE)
        session.add(w)
        session.flush()
    return w


def _add_movement(
    session: Session,
    tx: Transaction,
    row: BinanceRow,
    *,
    direction: Direction,
    value_eur: Decimal | None,
    result: ImportResult,
) -> None:
    asset = get_or_create_asset(session, row.coin, chain=Chain.BINANCE)
    amount = abs(row.change)
    needs_price = value_eur is None and not asset.is_fiat and amount > 0
    price_eur = (value_eur / amount) if (value_eur is not None and amount) else None
    mv = Movement(
        transaction_id=tx.id,
        direction=direction,
        asset_id=asset.id,
        amount=amount,
        value_eur=value_eur,
        price_eur=price_eur,
        price_source="binance_eur" if value_eur is not None else None,
        needs_price=needs_price,
    )
    session.add(mv)
    result.movements += 1
    if needs_price:
        result.needs_price += 1


def import_binance_file(session: Session, path: str | Path) -> ImportResult:
    rows = parse_binance_xlsx(path)
    wallet = get_or_create_binance_wallet(session)
    result = ImportResult()

    # Separate the special "Binance Convert" stream; handle the rest row-by-row
    # except spot trades which we group by timestamp.
    converts = [r for r in rows if r.operation.lower() == "binance convert"]
    _import_converts(session, wallet, converts, result)

    # Group spot-trade legs by exact timestamp.
    trade_groups: dict[datetime, list[BinanceRow]] = {}
    for r in rows:
        op = r.operation.lower()
        if op == "binance convert":
            continue
        if op in _TRADE_OPS:
            trade_groups.setdefault(r.time, []).append(r)
            continue
        _import_single(session, wallet, r, result)

    for ts, legs in trade_groups.items():
        _import_trade_group(session, wallet, ts, legs, result)

    session.commit()
    return result


def _new_tx(session: Session, wallet: Wallet, ts: datetime, ttype: TxType,
            external_id: str | None = None, notes: str | None = None) -> Transaction:
    tx = Transaction(
        datetime_utc=ts, type=ttype, wallet_id=wallet.id, source="binance",
        external_id=external_id, notes=notes,
    )
    session.add(tx)
    session.flush()
    return tx


def _import_converts(session: Session, wallet: Wallet, converts: list[BinanceRow],
                     result: ImportResult) -> None:
    """Pair consecutive opposite-sign Convert rows into TRADE transactions."""
    pending_credit: BinanceRow | None = None
    pending_debit: BinanceRow | None = None

    def flush():
        nonlocal pending_credit, pending_debit
        if pending_credit and pending_debit:
            credit, debit = pending_credit, pending_debit
            ts = min(credit.time, debit.time)
            # If either leg is EUR, that fixes the valuation of the whole trade.
            eur_value: Decimal | None = None
            if credit.coin.upper() == "EUR":
                eur_value = abs(credit.change)
            elif debit.coin.upper() == "EUR":
                eur_value = abs(debit.change)
            tx = _new_tx(session, wallet, ts, TxType.TRADE,
                         external_id=f"convert:{ts.isoformat()}:{debit.coin}->{credit.coin}",
                         notes="Binance Convert")
            _add_movement(session, tx, debit, direction=Direction.OUT,
                          value_eur=eur_value, result=result)
            _add_movement(session, tx, credit, direction=Direction.IN,
                          value_eur=eur_value, result=result)
            result.transactions += 1
            pending_credit = pending_debit = None

    for r in converts:
        if r.change > 0:
            pending_credit = r
        elif r.change < 0:
            pending_debit = r
        flush()
    if pending_credit or pending_debit:
        result.warnings.append("Quedó una pierna de Convert sin emparejar; revisar.")


def _import_trade_group(session: Session, wallet: Wallet, ts: datetime,
                        legs: list[BinanceRow], result: ImportResult) -> None:
    eur_value: Decimal | None = None
    for leg in legs:
        if leg.coin.upper() == "EUR":
            eur_value = abs(leg.change)
    tx = _new_tx(session, wallet, ts, TxType.TRADE, notes="Binance Spot")
    for leg in legs:
        op = leg.operation.lower()
        direction = Direction.FEE if op == "transaction fee" else (
            Direction.IN if leg.change > 0 else Direction.OUT
        )
        _add_movement(session, tx, leg, direction=direction, value_eur=eur_value,
                      result=result)
    result.transactions += 1


def _import_single(session: Session, wallet: Wallet, r: BinanceRow,
                   result: ImportResult) -> None:
    op = r.operation.lower()
    coin_is_eur = r.coin.upper() == "EUR"

    if op in _INCOME_OPS:
        ttype = _INCOME_OPS[op]
        direction = Direction.IN
    elif op in ("deposit", "fiat deposit"):
        ttype = TxType.DEPOSIT
        direction = Direction.IN
    elif op in ("withdraw", "fiat withdraw"):
        ttype = TxType.WITHDRAWAL
        direction = Direction.OUT
    elif op == "fee":
        ttype = TxType.FEE
        direction = Direction.FEE
    else:
        # Unknown op: record as deposit/withdrawal by sign so balances stay right.
        ttype = TxType.DEPOSIT if r.change > 0 else TxType.WITHDRAWAL
        direction = Direction.IN if r.change > 0 else Direction.OUT
        result.warnings.append(f"Operación Binance no mapeada: '{r.operation}'")

    # Fiat in/out carries its own EUR value; crypto deposits need a price.
    value_eur = abs(r.change) if coin_is_eur else None
    tx = _new_tx(session, wallet, r.time, ttype, notes=r.operation)
    _add_movement(session, tx, r, direction=direction, value_eur=value_eur,
                  result=result)
    result.transactions += 1
