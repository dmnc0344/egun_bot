"""Ermittelt übliche Preise aus beendeten Angeboten und erkennt Angebote darunter."""

from __future__ import annotations

import hashlib
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median

from .labels import BATCH_SIZE, Label, Labeler, LabelError
from .models import Listing, Market
from .rules import BUY_NOW, ENDING, title_allowed
from .store import Ended, Store
from .text import describe_prices, format_price

log = logging.getLogger("egun_bot")

HISTORY_REFRESH = timedelta(hours=24)
HISTORY_DAYS = 365
MAX_ATTEMPTS = 2  # je Titel und Programmstart, begrenzt die Kosten bei Fehlern


@dataclass(frozen=True)
class Reference:
    """Üblicher Preis eines Modells und woher er stammt."""

    price: Decimal
    offers: tuple[Ended, ...]
    from_sales: bool  # False: nur Preisforderungen, keine Verkäufe


@dataclass(frozen=True)
class Bargain:
    listing: Listing
    reason: str
    price: Decimal
    label: Label
    reference: Reference

    @property
    def discount(self) -> int:
        return int((1 - self.price / self.reference.price) * 100)


class MarketWatch:
    def __init__(self, market: Market, client, labeler: Labeler, store: Store, model: str):
        self.market = market
        self.name = market.name
        self._client = client
        self._labeler = labeler
        self._store = store
        # Neue Beschreibung oder neues Sprachmodell: Titel werden neu eingeordnet.
        self._spec = hashlib.sha256(f"{model}\n{market.wanted}".encode()).hexdigest()[:16]
        # Neuer Suchbegriff: Die Preishistorie wird neu geladen.
        self._history = f"{market.name}\n{market.query}"
        self._attempts: Counter[str] = Counter()
        self._refreshed: datetime | None = None

    def bargains(self, now: datetime) -> list[Bargain]:
        running, ended, labels = self._load(now)
        asks = self._asks(running, now)
        found = []
        for listing in running:
            label = labels.get(listing.item_id)
            if label is None or not label.relevant or not label.key:
                continue
            reference = find_reference(
                listing.item_id, label, ended, asks, labels, self.market.min_sales
            )
            if reference is None:
                continue
            for reason, price in self._prices(listing, now):
                limit = reference.price * (100 - self.market.discount_percent) / 100
                if price <= limit:
                    found.append(Bargain(listing, reason, price, label, reference))
        return found

    def report(self, now: datetime) -> str:
        """Marktübersicht je Modell als Text."""
        running, ended, labels = self._load(now)
        groups: dict[str, list[tuple[Ended, Label]]] = defaultdict(list)
        for offer in [*ended, *self._asks(running, now)]:
            label = labels.get(offer.item_id)
            if label and label.relevant and label.key:
                groups[label.key].append((offer, label))
        lines = [f"Marktübersicht: {self.name}"]

        def sales_count(entries):
            return sum(offer.sold for offer, _ in entries)

        for entries in sorted(groups.values(), key=lambda e: (-sales_count(e), e[0][1].model)):
            lines.append(f"\n{entries[0][1].model}")
            bare = [(o, lab) for o, lab in entries if not lab.extras]
            for title, wanted in (("Verkauft, neu", "new"), ("Verkauft, gebraucht", "used"),
                                  ("Verkauft, Zustand unbekannt", "unknown")):
                prices = [o.price for o, lab in bare if o.sold and lab.condition == wanted]
                if prices:
                    lines.append(f"  {title}: {describe_prices(prices)}")
            unsold = [o.price for o, _ in bare if not o.sold and o.ended_at <= now]
            if unsold:
                lines.append(f"  Nicht verkauft: {describe_prices(unsold)}")
            extras = [o.price for o, lab in entries if o.sold and lab.extras]
            if extras:
                lines.append(f"  Verkauft mit Zubehör: {describe_prices(extras)}")
            current = [o for o, _ in entries if o.ended_at > now]
            if current:
                cheapest = min(current, key=lambda o: o.price)
                lines.append(
                    f"  Aktuell {len(current)} Sofortkauf-Angebote, günstigstes "
                    f"{format_price(cheapest.price)}: {item_url(cheapest.item_id)}"
                )
        if len(lines) == 1:
            lines.append("Keine passenden Angebote gefunden.")
        return "\n".join(lines)

    # --- Daten laden -----------------------------------------------------

    def _load(self, now: datetime) -> tuple[list[Listing], list[Ended], dict[str, Label]]:
        if self._refreshed is None or now - self._refreshed >= HISTORY_REFRESH:
            self._refresh_history(now)
            self._refreshed = now
        running = [
            x for x in self._client.running(self.market)
            if title_allowed(x.title, (), self.market.exclude) and x.ends_at > now
        ]
        ended = self._store.ended(self._history, now - timedelta(days=HISTORY_DAYS))
        titles = {o.item_id: (o.title, o.condition) for o in ended}
        for x in running:
            # Nur einordnen, was gebraucht wird. Das begrenzt die Kosten.
            if self._is_ask(x) or self._prices(x, now):
                titles[x.item_id] = (x.title, x.condition)
        return running, ended, self._labels(titles)

    def _refresh_history(self, now: datetime) -> None:
        known = self._store.ended_ids(self._history)
        for page in self._client.ended(self.market):
            offers = [
                offer for x in page
                if title_allowed(x.title, (), self.market.exclude)
                and (offer := to_ended(x)) is not None
                and offer.price >= (self.market.min_price or 0)
            ]
            self._store.add_ended(self._history, offers)
            # Neueste zuerst: Ab einer vollständig bekannten Seite folgt nichts Neues.
            if offers and all(offer.item_id in known for offer in offers):
                break

    def _labels(self, titles: dict[str, tuple[str, str]]) -> dict[str, Label]:
        labels = self._store.labels(self._spec)
        missing = [
            i for i in titles if i not in labels and self._attempts[i] < MAX_ATTEMPTS
        ]
        errors = []
        batches = [missing[i:i + BATCH_SIZE] for i in range(0, len(missing), BATCH_SIZE)]
        for batch in batches:
            self._attempts.update(batch)
            known = sorted({lab.model for lab in labels.values() if lab.relevant and lab.key})
            try:
                result = self._labeler(self.market.wanted, [titles[i] for i in batch], known)
            except LabelError as exc:
                log.warning("Einordnung von %d Titeln fehlgeschlagen: %s", len(batch), exc)
                errors.append(exc)
                continue
            new = {batch[nr]: label for nr, label in result.items()}
            self._store.add_labels(self._spec, new)
            labels.update(new)
        if errors and len(errors) == len(batches):
            raise errors[-1]
        return labels

    # --- Preise ----------------------------------------------------------

    def _is_ask(self, x: Listing) -> bool:
        return x.buy_now is not None and x.buy_now >= (self.market.min_price or 0)

    def _asks(self, running: list[Listing], now: datetime) -> list[Ended]:
        return [
            Ended(x.item_id, x.title, x.condition, x.buy_now, False, x.ends_at)
            for x in running if self._is_ask(x)
        ]

    def _prices(self, x: Listing, now: datetime) -> list[tuple[str, Decimal]]:
        """Preise, zu denen das Angebot jetzt interessant sein könnte."""
        prices = []
        if self._is_ask(x):
            prices.append((BUY_NOW, x.buy_now))
        ending = x.ends_at - now <= timedelta(minutes=self.market.ending_within_minutes)
        if x.price is not None and ending:
            prices.append((ENDING, x.price))
        limit = self.market.max_price
        return [(reason, p) for reason, p in prices if limit is None or p <= limit]


def to_ended(x: Listing) -> Ended | None:
    """Übersetzt ein beendetes Angebot in einen Verkauf oder eine erfolglose Forderung."""
    if x.outcome == "negotiated":
        return None  # über Preisvorschlag verkauft, tatsächlicher Preis unbekannt
    # Nach den AGB kommt der Vertrag mit dem Höchstbietenden zustande.
    sold = x.outcome == "sold" or (not x.outcome and x.has_bids)
    price = x.buy_now if x.buy_now is not None else x.price
    if price is None:
        return None
    return Ended(x.item_id, x.title, x.condition, price, sold, x.ends_at)


def find_reference(
    item_id: str, label: Label, ended: list[Ended], asks: list[Ended],
    labels: dict[str, Label], minimum: int,
) -> Reference | None:
    """Sucht vergleichbare Angebote. Im Zweifel wird nicht verglichen."""

    def comparable(offer: Ended) -> bool:
        other = labels.get(offer.item_id)
        return (
            other is not None and other.relevant and other.key == label.key
            and offer.item_id != item_id
            # Preise mit Zubehör würden den Vergleichspreis verfälschen.
            and not other.extras
            # Gebrauchtes oder Unklares nie an Neupreisen messen.
            and (label.condition == "new" or other.condition == "used")
        )

    matching = [offer for offer in ended if comparable(offer)]
    sales = [offer for offer in matching if offer.sold]
    if len(sales) >= minimum:
        return Reference(median(o.price for o in sales), tuple(sales), True)
    # Händler stellen dasselbe Angebot oft mehrfach ein. Es zählt nur einmal.
    forsale = {o.title.casefold(): o for o in [*matching, *filter(comparable, asks)] if not o.sold}
    if len(forsale) >= minimum:
        offers = tuple(forsale.values())
        return Reference(median(o.price for o in offers), offers, False)
    return None


def item_url(item_id: str) -> str:
    return f"https://www.egun.de/item/{item_id}"
