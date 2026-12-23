"""Formatiert Preise und Meldungen."""

from __future__ import annotations

from decimal import Decimal
from statistics import median


def format_price(value: Decimal | None) -> str:
    if value is None:
        return "unbekannt"
    text = f"{value:,.2f}"
    return text.replace(",", " ").replace(".", ",").replace(" ", ".") + " EUR"


def describe_prices(prices: list[Decimal]) -> str:
    if len(prices) == 1:
        return f"1-mal, {format_price(prices[0])}"
    return (
        f"{len(prices)}-mal, mittlerer Preis {format_price(median(prices))} "
        f"({format_price(min(prices))} bis {format_price(max(prices))})"
    )
