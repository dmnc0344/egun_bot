"""Datenmodelle, die alle Module gemeinsam nutzen."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class Listing:
    """Ein Angebot aus der Trefferliste."""

    item_id: str
    title: str
    url: str
    price: Decimal | None = None  # aktuelles Gebot bzw. Startpreis
    buy_now: Decimal | None = None  # Sofortkaufpreis
    ends_at: datetime | None = None  # immer mit Zeitzone
    permit: str = ""  # z. B. "EWB erforderlich"


@dataclass(frozen=True)
class Search:
    """Eine Suche aus der Konfigurationsdatei."""

    name: str
    query: str
    max_buy_now: Decimal | None = None
    max_bid: Decimal | None = None
    ending_within_minutes: int = 60
    min_price: Decimal | None = None
    must_contain: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
