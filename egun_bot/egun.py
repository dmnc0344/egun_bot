"""Ruft die öffentliche Suche von eGun ab und liest die Trefferliste aus.

Die Seite wird ohne Anmeldung gelesen. Der Bot bietet nicht und kauft nicht.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .models import Details, Listing, Market, Search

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
        found: list[Listing] = []
        for page in self._pages(search.name, search_params(search)):
            found += page
            if self._rest_is_irrelevant(search, page):
                break
        return _unique(found)

    def running(self, market: Market) -> list[Listing]:
        """Laufende Angebote. Ohne Preisfilter, weil sie auch als Vergleich dienen."""
        params = _params(market.query, asdes="asc")
        return _unique(x for page in self._pages(market.name, params) for x in page)

    def ended(self, market: Market) -> Iterator[list[Listing]]:
        """Beendete Angebote seitenweise, die neuesten zuerst."""
        return self._pages(market.name, _params(market.query, asdes="desc", status="ended"))

    def details(self, item_id: str) -> Details:
        return parse_details(self._get(f"{BASE_URL}/item/{item_id}", None))

    def _pages(self, name: str, params: dict[str, str]) -> Iterator[list[Listing]]:
        url, query = f"{BASE_URL}/search", params
        for _ in range(MAX_PAGES):
            listings, next_url = parse_page(self._get(url, query))
            yield listings
            if next_url is None:
                return
            url, query = next_url, None  # Der Weiter-Link enthält alle Parameter.
        log.warning(
            "%r hat mehr als %d Treffer, der Rest wird nicht geprüft. "
            "Bitte den Suchbegriff genauer fassen.", name, MAX_PAGES * 100,
        )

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
    # Grobe Vorauswahl durch eGun, die genaue Prüfung erfolgt in rules.py.
    return _params(search.query, asdes="asc", maxprice=str(math.ceil(limit)))


def _params(query: str, **extra: str) -> dict[str, str]:
    return {"query": query, "order": "ends", "per": "100", **extra}


def _unique(listings) -> list[Listing]:
    return list({x.item_id: x for x in listings}.values())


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
    condition = card.select_one(".badge--condition")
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
        condition=condition.get_text(strip=True) if condition else "",
        has_bids=card.select_one(".list-item__bidstate--has") is not None,
        outcome=_outcome(card),
    )


def parse_details(html: str) -> Details:
    soup = BeautifulSoup(html, "html.parser")
    description = soup.select_one(".auction-description__scroll")
    if description is None:
        raise ParseError("Artikelseite ohne Beschreibung")
    for element in description(["script", "style"]):
        element.decompose()

    def text(selector: str) -> str:
        element = soup.select_one(selector)
        return " ".join(element.get_text(" ", strip=True).split()) if element else ""

    facts = [
        " ".join(pair.get_text(" ", strip=True).split())
        for pair in soup.select(".item-details__pair")
    ]
    facts = [x for x in facts if x.startswith(("Zustand", "Versandkosten", "Artikelstandort"))]
    shipping = next((x for x in facts if x.startswith("Versandkosten")), "")
    score = text(".auction-seller__score").strip("()")
    seller = [text(".auction-seller__head .badge"), text(".seller-positive-pct"),
              f"{score} Bewertungen" if score else ""]
    return Details(
        description=" ".join(description.get_text(" ", strip=True).split()),
        facts="; ".join(facts),
        shipping=shipping.split("(")[0].strip(),
        seller=", ".join(x for x in seller if x),
    )


def _outcome(card) -> str:
    element = card.select_one(".list-item__outcome")
    if element is None:
        return ""
    text = element.get_text(strip=True)
    if text.startswith("nicht"):
        return "unsold"
    if card.select_one(".list-item__haggle"):  # "oder Preisvorschlag"
        return "negotiated"
    return "sold"  # "verkauft" oder "teilweise verkauft"


def parse_price(text: str) -> Decimal:
    match = PRICE.search(text)
    if match is None:
        raise ValueError(f"Kein Preis erkennbar in {text!r}")
    return Decimal(f"{match[1].replace('.', '')}.{match[2] or '0'}")
