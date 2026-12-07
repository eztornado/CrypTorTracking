"""Pricing resolution: manual overrides must win over automatic sources."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlmodel import Session

from app.assets import get_or_create_asset
from app.models import PriceOverride
from app.pricing.service import resolve_price_eur


class _NoNetwork:
    def get(self, *args, **kwargs):  # pragma: no cover - only called on failure
        raise AssertionError("network must not be used when a manual override exists")


def test_manual_override_wins_for_non_eur_fiat(session: Session) -> None:
    asset = get_or_create_asset(session, "USD")
    day = date(2024, 1, 1)
    session.add(PriceOverride(asset_id=asset.id, day=day, price_eur=Decimal("0.9")))
    session.commit()

    price, source = resolve_price_eur(session, asset, day, _NoNetwork())

    assert price == Decimal("0.9")
    assert source == "manual"
