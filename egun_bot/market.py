"""Ermittelt übliche Preise aus beendeten Angeboten und erkennt Angebote darunter."""

from __future__ import annotations

import hashlib
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median

import requests

from .egun import ParseError
from .labels import BATCH_SIZE, Check, Claude, Label, LabelError
from .models import Details, Listing, Market
from .rules import BUY_NOW, ENDING, FINAL, title_allowed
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
    from_sales: bool  # False: auch Preisforderungen, weil Verkäufe fehlen


@dataclass(frozen=True)
class Bargain:
    listing: Listing
    reason: str
    price: Decimal
    label: Label
    reference: Reference
    limit: Decimal  # bis zu diesem Preis gilt das Angebot als Schnäppchen
    details: Details | None = None
    check: Check | None = None  # None: Beschreibung konnte nicht geprüft werden

    @property
    def discount(self) -> int:
        return int((1 - self.price / self.reference.price) * 100)


class MarketWatch:
    def __init__(
        self, market: Market, client, claude: Claude, store: Store, final_minutes: int = 20
    ):
        self.market = market
        self.name = market.name
        self._client = client
        self._claude = claude
        self._final = timedelta(minutes=final_minutes)
        self._store = store
        # Neue Beschreibung oder neues Sprachmodell: Titel werden neu eingeordnet.
        self._spec = hashlib.sha256(f"{claude.model}\n{market.wanted}".encode()).hexdigest()[:16]
        # Neuer Suchbegriff: Die Preishistorie wird neu geladen.
        self._history = f"{market.name}\n{market.query}"
        self._attempts: Counter[str] = Counter()
        self._check_attempts: Counter[str] = Counter()
        self._refreshed: datetime | None = None

    def bargains(self, now: datetime) -> list[Bargain]:
        running, ended, labels = self._load(now)
        asks = self._asks(running, now)
        hidden = self._store.hidden(self.name)
        found = []
        for listing in running:
            label = labels.get(listing.item_id)
            if label is None or not label.relevant or not label.key or label.key in hidden:
                continue
            for reason, price in self._prices(listing, now):

                def evaluate(label, listing=listing, reason=reason, price=price):
                    reference = find_reference(
                        listing.item_id, label, ended, asks, labels, self.market.min_sales
                    )
                    if reference is None:
                        return None
                    limit = bargain_limit(reference, self.market.discount_percent)
                    if price > limit:
                        return None
                    return Bargain(listing, reason, price, label, reference, limit)

                bargain = evaluate(label)
                if bargain is None:
                    continue
                # Erst jetzt die Artikelseite lesen: Das betrifft nur wenige Angebote.
                details, check = self._check(listing, label)
                if check is not None:
                    if not check.matches or check.broken:
                        log.info("Aussortiert: %s (%s)", listing.title, check.summary)
                        continue
                    # Die Beschreibung ist genauer als der Titel. Neu bewerten, weil etwa
                    # ein als neu eingestuftes Angebot gebraucht sein kann.
                    bargain = evaluate(refine(label, check))
                    if bargain is None:
                        log.info("Nach Prüfung kein Schnäppchen: %s", listing.title)
                        continue
                found.append(replace(bargain, details=details, check=check))
        return found

    def _check(self, listing: Listing, label: Label) -> tuple[Details | None, Check | None]:
        try:
            details = self._client.details(listing.item_id)
        except (requests.RequestException, ParseError) as exc:
            log.warning("Artikelseite %s nicht lesbar: %s", listing.item_id, exc)
            return None, None
        # Ändert der Verkäufer den Text, wird neu geprüft.
        text = f"{label.key}\n{details.facts}\n{details.description}"
        spec = f"{self._spec}:{hashlib.sha256(text.encode()).hexdigest()[:16]}"
        check = self._store.check(spec, listing.item_id)
        if check is None and self._check_attempts[listing.item_id] < MAX_ATTEMPTS:
            try:
                check = self._claude.check(
                    self.market.wanted, label.model, listing.title, details
                )
            except LabelError as exc:
                log.warning("Prüfung von %s fehlgeschlagen: %s", listing.item_id, exc)
                self._check_attempts[listing.item_id] += 1
            else:
                self._store.add_check(spec, listing.item_id, check)
        return details, check

    def report(self, now: datetime) -> str:
        """Marktübersicht je Modell als Text."""
        running, ended, labels = self._load(now)
        groups: dict[str, list[tuple[Ended, Label]]] = defaultdict(list)
        for offer in [*ended, *self._asks(running, now)]:
            label = labels.get(offer.item_id)
            if label and label.relevant and label.key:
                groups[label.key].append((offer, label))
        lines = [f"Marktübersicht: {self.name}"]
        hidden = self._store.hidden(self.name)

        def sales_count(entries):
            return sum(offer.sold for offer, _ in entries)

        for entries in sorted(groups.values(), key=lambda e: (-sales_count(e), e[0][1].model)):
            note = " (ausgeblendet)" if entries[0][1].key in hidden else ""
            lines.append(f"\n{entries[0][1].model}{note}")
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
            known = sorted({lab.model for lab in labels.values() if lab.relevant and lab.key})
            try:
                result = self._claude.label(self.market.wanted, [titles[i] for i in batch], known)
            except LabelError as exc:
                log.warning("Einordnung von %d Titeln fehlgeschlagen: %s", len(batch), exc)
                errors.append(exc)
                self._attempts.update(batch)
                continue
            # Zählt nur nach einer Antwort. Bei Verbindungsausfällen wird weiter versucht.
            self._attempts.update(batch)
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
        left = x.ends_at - now
        if x.price is not None and left <= timedelta(minutes=self.market.ending_within_minutes):
            prices.append((FINAL if left <= self._final else ENDING, x.price))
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


def refine(label: Label, check: Check) -> Label:
    """Ergänzt die Einordnung des Titels um die Angaben der Beschreibung."""
    return replace(
        label,
        condition=label.condition if check.condition == "unknown" else check.condition,
        extras=label.extras or check.extras,
    )


def bargain_limit(reference: Reference, discount_percent: int) -> Decimal:
    """Höchster Preis, der noch als Schnäppchen gilt."""
    prices = sorted(offer.price for offer in reference.offers)
    # Bei stark streuenden Preisen reicht der Abstand zum Median nicht: Höchstens ein
    # Viertel der Vergleichsangebote darf billiger gewesen sein.
    return min(
        reference.price * (100 - discount_percent) / 100,
        prices[len(prices) // 4],
    )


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
    # Die wenigen bekannten Verkäufe zählen mit, sonst wirken die Preise zu hoch.
    offers = (*sales, *forsale.values())
    if len(offers) >= minimum:
        return Reference(median(o.price for o in offers), offers, False)
    return None


def item_url(item_id: str) -> str:
    return f"https://www.egun.de/item/{item_id}"
