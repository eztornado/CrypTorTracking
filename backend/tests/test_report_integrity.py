"""Report serialisation, completeness and rounding guarantees."""
from __future__ import annotations

from decimal import Decimal

from sqlmodel import Session

from app.models import Direction, TxType
from app.tax.service import _eur, build_report, declaration_guide, report_to_dict

from .helpers import add_tx, add_wallet, dt


def test_money_rounding_is_half_up() -> None:
    assert _eur(Decimal("1.005")) == 1.01
    assert _eur(Decimal("1.004")) == 1.0
    assert _eur(Decimal("-1.005")) == -1.01


def test_report_to_dict_exposes_provisional_and_incomplete(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)
    add_tx(session, dt(2024, 2, 1), TxType.TRADE,
           [("BTC", Direction.OUT, "1", None)], w)

    data = report_to_dict(build_report(session, 2024))
    cap = data["resumen"]["ganancias_capital"]
    assert cap["total"] == 0.0
    assert cap["provisional"]["ganancia"] == -10000.0
    assert cap["provisional"]["operaciones_incompletas"] == 1
    assert len(data["operaciones_sin_valorar"]) == 1
    assert data["operaciones_sin_valorar"][0]["motivo"] == "sin_precio_venta"
    assert "metodologia" in data


def test_provisional_totals_are_coherent_across_categories(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "1", "10000")], w)
    # Complete gift: its gain belongs to the headline total.
    add_tx(session, dt(2024, 2, 1), TxType.GIFT_OUT,
           [("BTC", Direction.OUT, "0.5", "7500")], w)
    # Incomplete spot disposal: only in the provisional estimate.
    add_tx(session, dt(2024, 3, 1), TxType.TRADE,
           [("BTC", Direction.OUT, "0.5", None)], w)

    data = report_to_dict(build_report(session, 2024))
    cap = data["resumen"]["ganancias_capital"]
    assert cap["total"] == 2500.0
    prov = cap["provisional"]
    assert prov["ganancia"] == -2500.0
    # The provisional sale value and cost must add up to its gain.
    assert round(prov["precio_venta"] - prov["coste_adquisicion"], 2) == prov["ganancia"]


def test_declaration_guide_only_sums_complete_rows(session: Session) -> None:
    w = add_wallet(session, "W")
    add_tx(session, dt(2024, 1, 1), TxType.DEPOSIT,
           [("BTC", Direction.IN, "2", "20000")], w)
    # Complete sale: 1 BTC for 15k -> +5k.
    add_tx(session, dt(2024, 2, 1), TxType.TRADE,
           [("BTC", Direction.OUT, "1", "15000")], w)
    # Incomplete sale: 1 BTC with no price -> excluded from the guide.
    add_tx(session, dt(2024, 3, 1), TxType.TRADE,
           [("BTC", Direction.OUT, "1", None)], w)

    report = build_report(session, 2024)
    guide = declaration_guide(report)
    gp = guide["ganancias_patrimoniales"]
    assert gp["total_base_ahorro"] == 5000.0
    assert gp["total_provisional"] == -5000.0
    assert gp["operaciones_incompletas"] == 1
    assert guide["cuadre_ok"] is True
    assert len(guide["resumen_por_activo"]) == 1
    assert guide["resumen_por_activo"][0]["resultado_eur"] == 5000.0


def test_declaration_guide_does_not_merge_same_ticker_on_different_chains(
    session: Session,
) -> None:
    w = add_wallet(session, "W")
    # Two different long-tail assets sharing the ticker FOO. Their fifo_keys are
    # chain:contract, so they must stay as two independent declaration rows.
    from app.assets import get_or_create_asset
    from app.models import Chain, Movement, Transaction
    from decimal import Decimal as D

    a1 = get_or_create_asset(session, "FOO", chain=Chain.BSC, contract_address="0xaaa")
    a2 = get_or_create_asset(session, "FOO", chain=Chain.ETHEREUM, contract_address="0xbbb")
    assert a1.fifo_key != a2.fifo_key

    tx = Transaction(datetime_utc=dt(2024, 1, 1), type=TxType.DEPOSIT,
                     wallet_id=w.id, source="test")
    session.add(tx)
    session.flush()
    for asset in (a1, a2):
        session.add(Movement(transaction_id=tx.id, direction=Direction.IN,
                             asset_id=asset.id, amount=D("10"), value_eur=D("100")))
    session.commit()

    for asset in (a1, a2):
        sell = Transaction(datetime_utc=dt(2024, 2, 1), type=TxType.TRADE,
                           wallet_id=w.id, source="test")
        session.add(sell)
        session.flush()
        session.add(Movement(transaction_id=sell.id, direction=Direction.OUT,
                             asset_id=asset.id, amount=D("10"), value_eur=D("200")))
        session.commit()

    guide = declaration_guide(build_report(session, 2024))
    assert len(guide["resumen_por_activo"]) == 2
    assert {r["fifo_key"] for r in guide["resumen_por_activo"]} == {
        a1.fifo_key, a2.fifo_key,
    }
