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
    condition: str = ""  # Zustandsangabe von eGun, z. B. "Neuware"
    has_bids: bool = False
    outcome: str = ""  # nur bei beendeten Angeboten: sold, unsold, negotiated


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


@dataclass(frozen=True)
class Market:
    """Eine Marktbeobachtung: Der übliche Preis wird aus Verkäufen ermittelt."""

    name: str
    query: str
    wanted: str
    max_price: Decimal | None = None
    min_price: Decimal | None = None
    discount_percent: int = 20
    min_sales: int = 3
    ending_within_minutes: int = 60
    exclude: tuple[str, ...] = ()


@dataclass(frozen=True)
class Details:
    """Angaben von der Artikelseite."""

    description: str
    facts: str  # Zustand, Versandkosten, Standort
    shipping: str = ""
    seller: str = ""  # Art und Bewertung, bewusst ohne Namen
