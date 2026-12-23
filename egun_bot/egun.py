"""Ruft die öffentliche Suche von eGun ab und liest die Trefferliste aus.

Die Seite wird ohne Anmeldung gelesen. Der Bot bietet nicht und kauft nicht.
"""

from __future__ import annotations

import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .models import Listing, Search

log = logging.getLogger("egun_bot")

BASE_URL = "https://www.egun.de"
USER_AGENT = "Mozilla/5.0 (compatible; private-listing-watcher/1.0)"
MAX_PAGES = 10  # je 100 Treffer
PAUSE_SECONDS = 3  # Mindestabstand zwischen zwei Seitenabrufen
PRICE = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?\s*€")


class ParseError(RuntimeError):
    """Die Seite sieht anders aus als erwartet, vermutlich wurde sie umgebaut."""


class EgunClient:
    def __init__(self, session=None, sleep=time.sleep, clock=lambda: datetime.now(timezone.utc)):
        self._session = session or requests.Session()
        self._session.headers["User-Agent"] = USER_AGENT
        self._sleep = sleep
        self._clock = clock
        self._first_request = True

    def search(self, search: Search) -> list[Listing]:
        found: dict[str, Listing] = {}
        url, params = f"{BASE_URL}/search", search_params(search)
        for _ in range(MAX_PAGES):
            listings, next_url = parse_page(self._get(url, params))
            found.update((listing.item_id, listing) for listing in listings)
            if next_url is None or self._rest_is_irrelevant(search, listings):
                return list(found.values())
            url, params = next_url, None  # Der Weiter-Link enthält alle Parameter.
        log.warning(
            "Suche %r hat mehr als %d Treffer. Später endende Angebote werden nicht "
            "geprüft. Bitte den Suchbegriff genauer fassen.", search.name, len(found),
        )
        return list(found.values())

    def _rest_is_irrelevant(self, search: Search, listings: list[Listing]) -> bool:
        # Die Treffer sind nach Endzeit sortiert. Ohne Sofortkauf-Grenze sind
        # Angebote nach Ablauf des Meldezeitraums daher uninteressant.
        if search.max_buy_now is not None or not listings:
            return False
        limit = self._clock() + timedelta(minutes=search.ending_within_minutes)
        return listings[-1].ends_at > limit

    def _get(self, url: str, params: dict | None) -> str:
        if not self._first_request:
            self._sleep(PAUSE_SECONDS)
        self._first_request = False
        response = self._session.get(url, params=params, timeout=30)
        response.raise_for_status()
        response.encoding = "utf-8"
        return response.text


def search_params(search: Search) -> dict[str, str]:
    limit = max(p for p in (search.max_buy_now, search.max_bid) if p is not None)
    return {
        "query": search.query,
        # Grobe Vorauswahl durch eGun, die genaue Prüfung erfolgt in rules.py.
        "maxprice": str(math.ceil(limit)),
        "order": "ends",
        "asdes": "asc",
        "per": "100",
    }


def parse_page(html: str) -> tuple[list[Listing], str | None]:
    """Gibt die Angebote einer Seite und die Adresse der nächsten Seite zurück."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("div.list-item")
    if not cards:
        if "Keine Artikel gefunden" in soup.get_text():
            return [], None
        raise ParseError("Weder Treffer noch der Hinweis 'Keine Artikel gefunden' vorhanden")

    listings = []
    for card in cards:
        try:
            listings.append(_parse_card(card))
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            log.warning("Ein Angebot war nicht lesbar und wird übersprungen: %r", exc)
    if not listings:
        raise ParseError(f"Keines der {len(cards)} Angebote war lesbar")

    # Nicht einfach Seitenzahlen hochzählen: Bei zu hoher Zahl liefert eGun erneut
    # die letzte Seite statt einer leeren.
    for link in soup.select("nav.pagination a.pagination__step[href]"):
        if "Weiter" in link.get_text():
            return listings, urljoin(BASE_URL, link["href"])
    return listings, None


def _parse_card(card) -> Listing:
    href = card.select_one("a.list-item__link")["href"]
    item_id = re.match(r"/item/(\d+)", href).group(1)
    label = card.select_one(".list-item__price-label").get_text(strip=True)
    price = parse_price(card.select_one(".list-item__price").get_text())
    if label == "Sofortkauf":  # reines Festpreisangebot
        bid, buy_now = None, price
    else:  # "Startpreis" oder "Aktuelles Gebot", optional mit Sofortkauf
        extra = card.select_one(".list-item__buynow")
        bid, buy_now = price, parse_price(extra.get_text()) if extra else None
    return Listing(
        item_id=item_id,
        title=" ".join(card.select_one(".list-item__title-text").get_text().split()),
        url=f"{BASE_URL}/item/{item_id}",
        price=bid,
        buy_now=buy_now,
        ends_at=datetime.fromtimestamp(
            int(card.select_one(".list-item__ends")["data-ends"]), timezone.utc
        ),
        permit=" / ".join(
            dict.fromkeys(b["title"] for b in card.select(".badge--legal[title]"))
        ),
    )


def parse_price(text: str) -> Decimal:
    match = PRICE.search(text)
    if match is None:
        raise ValueError(f"Kein Preis erkennbar in {text!r}")
    return Decimal(f"{match[1].replace('.', '')}.{match[2] or '0'}")
