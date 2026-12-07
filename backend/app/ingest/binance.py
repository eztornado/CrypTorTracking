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
* Re-importing the same export is idempotent: every transaction gets a
  deterministic ``external_id`` derived from its rows, and existing ids are
  skipped. This prevents the classic "import twice = double the gains" error.
* Only positive balances of an income operation are income. A negative
  "Staking Purchase" / "Simple Earn Subscription" is a transfer to an earning
  product, not a taxable reward.
"""
from __future__ import annotations

import hashlib
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

from sqlmodel import Session, select

from ..assets import get_or_create_asset, normalize_symbol
from ..models import (
    Asset,
    Chain,
    Direction,
    Movement,
    Transaction,
    TxType,
    Wallet,
    WalletKind,
)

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
# Only genuine rewards/income belong here; subscriptions/redemptions are
# transfers (the money stays yours).
_INCOME_OPS = {
    "staking rewards": TxType.STAKING,
    "simple earn flexible interest": TxType.INTEREST,
    "simple earn locked rewards": TxType.STAKING,
    "savings interest": TxType.INTEREST,
    "distribution": TxType.AIRDROP,
    "airdrop assitance": TxType.AIRDROP,
    "airdrop assistance": TxType.AIRDROP,
    "cash voucher distribution": TxType.REWARD,
    "commission rebate": TxType.REWARD,
    "referral commission": TxType.REWARD,
    "launchpool interest": TxType.STAKING,
}
# Operations that move funds between the user's own Binance products. They are
# neutral for FIFO: the original acquisition lot must survive the round-trip.
_TRANSFER_OPS = {
    "staking purchase", "staking redemption",
    "simple earn flexible subscription", "simple earn flexible redemption",
    "simple earn locked subscription", "simple earn locked redemption",
    "savings purchase", "savings redemption",
    "launchpool subscription", "launchpool redemption",
    "transfer", "spot to funding", "funding to spot",
    "fiat to spot", "spot to fiat",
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
    skipped_existing: int = 0
    adopted_legacy: int = 0
    warnings: list[str] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.warnings is None:
            self.warnings = []


@dataclass
class _ImportCache:
    """In-memory lookups so one import does not query per transaction."""
    external_ids: set[str]
    legacy_by_key: dict[tuple, list[Transaction]]
    movements_by_tx: dict[int, list[Movement]]


def get_or_create_binance_wallet(session: Session) -> Wallet:
    w = session.exec(
        select(Wallet).where(Wallet.chain == Chain.BINANCE)
    ).first()
    if w is None:
        w = Wallet(label="Binance", chain=Chain.BINANCE, kind=WalletKind.EXCHANGE)
        session.add(w)
        session.flush()
    return w


def _row_fingerprint(r: BinanceRow) -> str:
    raw = f"{r.time.isoformat()}|{r.account}|{r.operation}|{r.coin}|{r.change}|{r.remark}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _assign_uids(rows: list[BinanceRow]) -> dict[int, str]:
    """Give every parsed row a deterministic id, including repeated identical
    rows (same time/op/coin/amount). Re-importing the same file yields the same
    ids; a genuinely duplicated event inside one file stays distinct."""
    counts: dict[str, int] = defaultdict(int)
    uids: dict[int, str] = {}
    for r in rows:
        base = _row_fingerprint(r)
        n = counts[base]
        counts[base] += 1
        uids[id(r)] = f"{base}:{n}"
    return uids


def _tx_external_id(prefix: str, rows: list[BinanceRow], uids: dict[int, str]) -> str:
    keys = "|".join(sorted(uids[id(r)] for r in rows))
    digest = hashlib.sha1(keys.encode("utf-8")).hexdigest()[:28]
    return f"binance:{prefix}:{digest}"


def _naive_utc(value: datetime) -> datetime:
    """Normalise datetimes for dict keys (SQLite returns naive UTC values)."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _row_direction(row: BinanceRow) -> Direction:
    if row.operation.lower() == "transaction fee":
        return Direction.FEE
    return Direction.IN if row.change > 0 else Direction.OUT


def _expected_signature(legs: list[BinanceRow]) -> list[tuple]:
    return sorted(
        (normalize_symbol(leg.coin), _row_direction(leg).value, abs(leg.change))
        for leg in legs
    )


def _build_import_cache(session: Session, wallet: Wallet) -> _ImportCache:
    """Preload ids and legacy candidates once per import (not per transaction).

    Old Binance imports used ``external_id=None`` for spot/single rows and a
    timestamp-based id for converts. Without adoption, re-importing the same
    export would duplicate every one of those operations. Matching is done in
    memory by timestamp + exact leg signature.
    """
    external_ids = set(session.exec(
        select(Transaction.external_id).where(Transaction.external_id.is_not(None))
    ).all())
    wallet_txs = session.exec(
        select(Transaction).where(
            Transaction.wallet_id == wallet.id,
            Transaction.source == "binance",
        )
    ).all()
    legacy = [
        tx for tx in wallet_txs
        if not (tx.external_id and tx.external_id.startswith("binance:"))
    ]

    movements_by_tx: dict[int, list[Movement]] = defaultdict(list)
    signatures: dict[int, list[tuple]] = defaultdict(list)
    if legacy:
        rows = session.exec(
            select(Movement, Asset)
            .join(Asset, Movement.asset_id == Asset.id)
            .where(Movement.transaction_id.in_([tx.id for tx in legacy]))
        ).all()
        for mv, asset in rows:
            movements_by_tx[mv.transaction_id].append(mv)
            signatures[mv.transaction_id].append(
                (normalize_symbol(asset.symbol), mv.direction.value, mv.amount)
            )

    legacy_by_key: dict[tuple, list[Transaction]] = defaultdict(list)
    for tx in legacy:
        key = (_naive_utc(tx.datetime_utc), tuple(sorted(signatures.get(tx.id, []))))
        legacy_by_key[key].append(tx)
    return _ImportCache(external_ids, legacy_by_key, movements_by_tx)


def _add_movement(
    session: Session,
    tx: Transaction,
    row: BinanceRow,
    *,
    direction: Direction,
    value_eur: Decimal | None,
    result: ImportResult,
    needs_price: bool | None = None,
    existing: list[Movement] | None = None,
) -> None:
    asset = get_or_create_asset(session, row.coin, chain=Chain.BINANCE)
    amount = abs(row.change)
    if needs_price is None:
        # Fiat EUR carries its own value; other fiat (USD, GBP…) is resolved via
        # FX by the pricing service. Transfers explicitly pass needs_price=False.
        needs_price = value_eur is None and amount > 0
    price_eur = (value_eur / amount) if (value_eur is not None and amount) else None

    # Legacy adoption: update the old leg in place so a re-import repairs the
    # previous fee/valuation bug without losing manual prices or movement ids.
    if existing:
        match = next(
            (m for m in existing
             if m.asset_id == asset.id and m.direction == direction
             and m.amount == amount),
            None,
        )
        if match is not None:
            existing.remove(match)
            if not (match.price_is_manual and match.value_eur is not None):
                match.value_eur = value_eur
                match.price_eur = price_eur
                match.price_source = "binance_eur" if value_eur is not None else None
                match.needs_price = needs_price
            else:
                match.needs_price = False
            session.add(match)
            result.movements += 1
            if match.needs_price:
                result.needs_price += 1
            return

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


def _purge_unmatched(session: Session, existing: list[Movement]) -> None:
    """Remove legacy legs not present in the new export (safety net).

    A signature match should consume every old leg, but deleting leftovers
    prevents an adopted transaction from keeping phantom movements that would
    otherwise feed FIFO and inflate quantities/cost basis.
    """
    for mv in existing:
        session.delete(mv)


def import_binance_file(session: Session, path: str | Path) -> ImportResult:
    rows = parse_binance_xlsx(path)
    return import_binance_rows(session, rows)


def import_binance_rows(session: Session, rows: list[BinanceRow]) -> ImportResult:
    """Import already-parsed rows (exposed for tests and alternative readers)."""
    wallet = get_or_create_binance_wallet(session)
    result = ImportResult()
    uids = _assign_uids(rows)
    cache = _build_import_cache(session, wallet)

    # Separate the special "Binance Convert" stream; handle the rest row-by-row
    # except spot trades which we group by timestamp.
    converts = [r for r in rows if r.operation.lower() == "binance convert"]
    _import_converts(session, wallet, converts, uids, result, cache)

    # Group spot-trade legs by exact timestamp.
    trade_groups: dict[datetime, list[BinanceRow]] = {}
    for r in rows:
        op = r.operation.lower()
        if op == "binance convert":
            continue
        if op in _TRADE_OPS:
            trade_groups.setdefault(r.time, []).append(r)
            continue
        _import_single(session, wallet, r, uids, result, cache)

    for ts, legs in trade_groups.items():
        _import_trade_group(session, wallet, ts, legs, uids, result, cache)

    session.commit()
    from ..tax.service import clear_balance_cache
    clear_balance_cache()
    return result


def _new_tx(
    session: Session,
    wallet: Wallet,
    ts: datetime,
    ttype: TxType,
    external_id: str,
    notes: str | None = None,
    *,
    legs: list[BinanceRow] | None = None,
    result: ImportResult | None = None,
    cache: _ImportCache,
) -> tuple[Transaction | None, list[Movement], bool]:
    """Create a transaction unless its deterministic id already exists.

    Returns ``(tx, existing_movements, adopted)``. When an old-format transaction
    is adopted, ``existing_movements`` holds its legs so they can be updated in
    place instead of duplicated.
    """
    if external_id in cache.external_ids:
        return None, [], False
    if legs:
        key = (_naive_utc(ts), tuple(_expected_signature(legs)))
        bucket = cache.legacy_by_key.get(key)
        if bucket:
            legacy = bucket.pop(0)
            if not bucket:
                del cache.legacy_by_key[key]
            legacy.external_id = external_id
            if notes:
                legacy.notes = notes
            session.add(legacy)
            cache.external_ids.add(external_id)
            existing = cache.movements_by_tx.pop(legacy.id, [])
            if result is not None:
                result.adopted_legacy += 1
            return legacy, existing, True
    cache.external_ids.add(external_id)
    tx = Transaction(
        datetime_utc=ts, type=ttype, wallet_id=wallet.id, source="binance",
        external_id=external_id, notes=notes,
    )
    session.add(tx)
    session.flush()
    return tx, [], False


def _import_converts(
    session: Session,
    wallet: Wallet,
    converts: list[BinanceRow],
    uids: dict[int, str],
    result: ImportResult,
    cache: _ImportCache,
) -> None:
    """Pair opposite-sign Convert rows into TRADE transactions.

    Rows are matched by proximity (≤60 s) rather than blindly by file order, so
    a debit-first export or two interleaved converts still pair correctly.
    """
    pending_credits: list[BinanceRow] = []
    pending_debits: list[BinanceRow] = []
    pairs: list[tuple[BinanceRow, BinanceRow]] = []  # (debit, credit)

    for r in sorted(converts, key=lambda x: x.time):
        if r.change > 0:
            match = next(
                (d for d in pending_debits
                 if abs((r.time - d.time).total_seconds()) <= 60
                 and d.coin.upper() != r.coin.upper()),
                None,
            )
            if match is not None:
                pending_debits.remove(match)
                pairs.append((match, r))
            else:
                pending_credits.append(r)
        elif r.change < 0:
            match = next(
                (c for c in pending_credits
                 if abs((r.time - c.time).total_seconds()) <= 60
                 and c.coin.upper() != r.coin.upper()),
                None,
            )
            if match is not None:
                pending_credits.remove(match)
                pairs.append((r, match))
            else:
                pending_debits.append(r)

    for debit, credit in pairs:
        ts = min(debit.time, credit.time)
        external_id = _tx_external_id("convert", [debit, credit], uids)
        tx, existing, adopted = _new_tx(
            session, wallet, ts, TxType.TRADE, external_id,
            notes="Binance Convert", legs=[debit, credit], result=result,
            cache=cache,
        )
        if tx is None:
            result.skipped_existing += 1
            continue
        # If either leg is EUR, that fixes the valuation of the whole trade.
        eur_value: Decimal | None = None
        if credit.coin.upper() == "EUR":
            eur_value = abs(credit.change)
        elif debit.coin.upper() == "EUR":
            eur_value = abs(debit.change)
        _add_movement(session, tx, debit, direction=Direction.OUT,
                      value_eur=eur_value, result=result, existing=existing)
        _add_movement(session, tx, credit, direction=Direction.IN,
                      value_eur=eur_value, result=result, existing=existing)
        if adopted:
            _purge_unmatched(session, existing)
        else:
            result.transactions += 1

    if pending_credits or pending_debits:
        result.warnings.append(
            "Quedaron piernas de Convert sin emparejar; revisar el fichero."
        )


def _import_trade_group(
    session: Session,
    wallet: Wallet,
    ts: datetime,
    legs: list[BinanceRow],
    uids: dict[int, str],
    result: ImportResult,
    cache: _ImportCache,
) -> None:
    external_id = _tx_external_id("trade", legs, uids)
    tx, existing, adopted = _new_tx(
        session, wallet, ts, TxType.TRADE, external_id, notes="Binance Spot",
        legs=legs, result=result, cache=cache,
    )
    if tx is None:
        result.skipped_existing += 1
        return

    # A non-fee EUR leg fixes the total trade value. A EUR *fee* is not the
    # trade value; it is just a cost leg. Using a fee as trade_value would value
    # the entire trade at the fee amount (the old importer bug). When the only
    # fiat leg is a fee, leave the crypto legs for the pricing service.
    fiat_main = [
        leg for leg in legs
        if leg.coin.upper() == "EUR" and leg.operation.lower() != "transaction fee"
    ]
    trade_value: Decimal | None = sum((abs(leg.change) for leg in fiat_main), Decimal("0")) \
        if fiat_main else None

    main_non_eur = [
        leg for leg in legs
        if leg.coin.upper() != "EUR" and leg.operation.lower() != "transaction fee"
    ]

    for leg in legs:
        op = leg.operation.lower()
        is_fee = op == "transaction fee"
        direction = Direction.FEE if is_fee else (
            Direction.IN if leg.change > 0 else Direction.OUT
        )
        value_eur: Decimal | None = None
        needs_price: bool | None = None

        if leg.coin.upper() == "EUR":
            # EUR is 1:1; even a EUR fee has a known value.
            value_eur = abs(leg.change)
            needs_price = False
        elif trade_value is not None:
            if is_fee:
                # Value the fee at the per-unit price of the same asset in the
                # main legs — never at the full trade value (old bug).
                ref = next(
                    (m for m in main_non_eur
                     if m.coin.upper() == leg.coin.upper() and m.change != 0),
                    None,
                )
                if ref is not None and len(main_non_eur) == 1:
                    unit = trade_value / abs(ref.change)
                    value_eur = unit * abs(leg.change)
                    needs_price = False
                else:
                    needs_price = True
            elif len(main_non_eur) == 1:
                # Typical one-in/one-out trade with a fiat counter-leg.
                value_eur = trade_value
                needs_price = False
            else:
                # Ambiguous multi-leg trade: let the pricing service value it.
                needs_price = True
        else:
            needs_price = True

        _add_movement(
            session, tx, leg, direction=direction, value_eur=value_eur,
            result=result, needs_price=needs_price, existing=existing,
        )

    if trade_value is not None and len(main_non_eur) > 1:
        result.warnings.append(
            f"Trade con varias patas no fiat a las {ts:%Y-%m-%d %H:%M:%S}: "
            "se valorará por el servicio de precios; revisa el detalle."
        )
    if adopted:
        _purge_unmatched(session, existing)
    else:
        result.transactions += 1


def _import_single(
    session: Session,
    wallet: Wallet,
    r: BinanceRow,
    uids: dict[int, str],
    result: ImportResult,
    cache: _ImportCache,
) -> None:
    op = r.operation.lower()
    coin_is_eur = r.coin.upper() == "EUR"
    needs_price: bool | None = None

    if op in _INCOME_OPS and r.change > 0:
        # Only credits are income. A negative "staking purchase" is a transfer.
        ttype = _INCOME_OPS[op]
        direction = Direction.IN
    elif op in _INCOME_OPS:
        ttype = TxType.TRANSFER
        direction = Direction.OUT
        needs_price = False
    elif op in _TRANSFER_OPS:
        ttype = TxType.TRANSFER
        direction = Direction.IN if r.change > 0 else Direction.OUT
        needs_price = False
    elif op in ("deposit", "fiat deposit"):
        ttype = TxType.DEPOSIT
        direction = Direction.IN
    elif op in ("withdraw", "fiat withdraw"):
        ttype = TxType.WITHDRAWAL
        direction = Direction.OUT
        # A withdrawal is treated as a non-taxable exit by the FIFO engine;
        # it does not need a sale price. Reclassify it if it was a sale/gift.
        needs_price = False
    elif op == "fee":
        ttype = TxType.FEE
        direction = Direction.FEE
    else:
        # Unknown op: record as deposit/withdrawal by sign so balances stay right.
        ttype = TxType.DEPOSIT if r.change > 0 else TxType.WITHDRAWAL
        direction = Direction.IN if r.change > 0 else Direction.OUT
        result.warnings.append(f"Operación Binance no mapeada: '{r.operation}'")

    external_id = _tx_external_id("row", [r], uids)
    tx, existing, adopted = _new_tx(
        session, wallet, r.time, ttype, external_id, notes=r.operation,
        legs=[r], result=result, cache=cache,
    )
    if tx is None:
        result.skipped_existing += 1
        return

    # Fiat EUR in/out carries its own EUR value; crypto needs a price.
    value_eur = abs(r.change) if coin_is_eur else None
    _add_movement(
        session, tx, r, direction=direction, value_eur=value_eur,
        result=result, needs_price=needs_price, existing=existing,
    )
    if adopted:
        _purge_unmatched(session, existing)
    else:
        result.transactions += 1
