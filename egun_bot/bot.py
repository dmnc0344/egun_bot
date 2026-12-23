"""Ablaufsteuerung: suchen, bewerten, melden."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from functools import partial
from zoneinfo import ZoneInfo

from .market import Bargain, MarketWatch
from .models import Listing, Search
from .rules import BUY_NOW, FINAL, matches
from .store import Ended, Store
from .telegram import TelegramError
from .text import format_price

log = logging.getLogger("egun_bot")
BERLIN = ZoneInfo("Europe/Berlin")
FAILURES_BEFORE_WARNING = 3
SUSPICIOUS_DISCOUNT = 50


@dataclass(frozen=True)
class Alert:
    item_id: str
    reason: str
    price: Decimal | None
    text: str
    buttons: tuple[tuple[str, str], ...] = ()


class Bot:
    def __init__(
        self,
        searches: Iterable[Search],
        fetch: Callable[[Search], list[Listing]],
        send: Callable[[str, Iterable[tuple[str, str]]], None],
        store: Store,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        markets: Iterable[MarketWatch] = (),
    ):
        self.fetch = fetch
        self.send = send
        self.store = store
        self.clock = clock
        # Name -> Funktion, die die aktuell zutreffenden Meldungen liefert
        self.jobs: dict[str, Callable[[], list[Alert]]] = {
            **{s.name: partial(self._search_alerts, s) for s in searches},
            **{m.name: partial(self._market_alerts, m) for m in markets},
        }
        self.failures = dict.fromkeys(self.jobs, 0)
        self.warned: set[str] = set()

    def run_once(self) -> int:
        """Führt alle Suchen einmal aus und gibt die Zahl der Meldungen zurück."""
        sent = 0
        for name, job in self.jobs.items():
            try:
                alerts = job()
            except Exception as exc:  # Eine defekte Suche darf die anderen nicht stoppen.
                log.exception("Suche %r fehlgeschlagen", name)
                self._record_failure(name, exc)
                continue
            self.failures[name] = 0
            self.warned.discard(name)
            sent += self._notify(name, alerts)
        self.store.cleanup(self.clock())
        return sent

    def _search_alerts(self, search: Search) -> list[Alert]:
        listings = self.fetch(search)
        log.info("Suche %r: %d Angebote", search.name, len(listings))
        now = self.clock()
        return [
            Alert(x.item_id, reason, x.buy_now if reason == BUY_NOW else x.price,
                  format_message(search.name, x, reason))
            for x in listings for reason in matches(x, search, now)
        ]

    def _market_alerts(self, watch: MarketWatch) -> list[Alert]:
        now = self.clock()
        bargains = watch.bargains(now)
        log.info("Markt %r: %d Schnäppchen", watch.name, len(bargains))
        return [
            Alert(
                b.listing.item_id, b.reason, b.price, format_bargain(watch.name, b, now),
                (("Modell ausblenden", f"hide:{self._model_id(watch, b)}"),),
            )
            for b in bargains
        ]

    def _model_id(self, watch: MarketWatch, bargain: Bargain) -> int:
        return self.store.model_id(watch.name, bargain.label.key, bargain.label.model)

    def handle(self, action: str) -> None:
        """Verarbeitet einen Knopfdruck, z. B. "hide:3"."""
        command, _, number = action.partition(":")
        if command not in ("hide", "show") or not number.isdecimal():
            log.warning("Unbekannte Aktion: %r", action)
            return
        hide = command == "hide"
        name = self.store.set_hidden(int(number), hide)
        if name is None:
            return
        if hide:
            self.send(f"{name} wird nicht mehr gemeldet.", (("Rückgängig", f"show:{number}"),))
        else:
            self.send(f"{name} wird wieder gemeldet.", ())

    def _notify(self, name: str, alerts: list[Alert]) -> int:
        sent = 0
        for alert in alerts:
            # Sofortkauf: Neue Meldung, wenn der Preis vom zuletzt gemeldeten abweicht.
            # Auktion: nur eine Meldung, nicht eine je Gebot.
            price = str(alert.price) if alert.reason == BUY_NOW else ""
            if self.store.was_last_sent(name, alert.item_id, alert.reason, price):
                continue
            try:
                self.send(alert.text, alert.buttons)
            except TelegramError as exc:
                # Nicht als gemeldet markieren: Der nächste Lauf versucht es erneut.
                log.error("Meldung nicht zugestellt: %s", exc)
                return sent
            self.store.mark_sent(name, alert.item_id, alert.reason, price, self.clock())
            sent += 1
        return sent

    def _record_failure(self, name: str, exc: Exception) -> None:
        self.failures[name] += 1
        if self.failures[name] < FAILURES_BEFORE_WARNING or name in self.warned:
            return
        try:
            self.send(
                f"Warnung: Die Suche \"{name}\" ist {self.failures[name]}-mal "
                f"in Folge fehlgeschlagen ({type(exc).__name__}). Details stehen im Protokoll.",
                (),
            )
        except TelegramError as error:
            log.error("Warnung nicht zugestellt: %s", error)
        else:
            self.warned.add(name)


def format_message(name: str, listing: Listing, reason: str, extra: Iterable[str] = ()) -> str:
    if reason == BUY_NOW:
        head, price = "Sofortkauf", f"Sofortkauf: {format_price(listing.buy_now)}"
    else:
        head = "Auktion endet in Kürze" if reason == FINAL else "Auktion endet bald"
        price = f"Aktueller Preis: {format_price(listing.price)}"
    lines = [f"{head} ({name})", listing.title, price, *extra]
    if listing.ends_at is not None:
        lines.append(f"Ende: {listing.ends_at.astimezone(BERLIN):%d.%m.%Y %H:%M} Uhr")
    if listing.condition:
        lines.append(f"Zustand: {listing.condition}")
    if listing.permit:
        lines.append(listing.permit)
    return "\n".join([*lines, listing.url])


def format_bargain(name: str, bargain: Bargain, now: datetime) -> str:
    def when(offer: Ended) -> str:
        if offer.ended_at > now:
            return "läuft noch"
        date = f"{offer.ended_at.astimezone(BERLIN):%d.%m.%Y}"
        return f"verkauft {date}" if offer.sold else f"nicht verkauft {date}"

    ref = bargain.reference
    sales = sum(offer.sold for offer in ref.offers)
    basis = "Verkäufen" if ref.from_sales else f"Angeboten, davon nur {sales} verkauft"
    extra = [
        f"Üblicher Preis für {bargain.label.model}: {format_price(ref.price)} "
        f"(aus {len(ref.offers)} {basis})",
        f"Ersparnis: {bargain.discount} %",
    ]
    if bargain.reason != BUY_NOW:
        extra.append(f"Lohnt sich bis zu einem Gebot von {format_price(bargain.limit)}")
    if bargain.check is None:
        extra.append("Beschreibung konnte nicht geprüft werden, bitte selbst lesen.")
    else:
        extra.append(f"Beschreibung: {bargain.check.summary}")
        if bargain.check.problems:
            extra.append(f"Achtung: {'; '.join(bargain.check.problems)}")
    if bargain.label.extras:
        extra.append("Enthält Zubehör, das im üblichen Preis nicht berücksichtigt ist.")
    if bargain.discount >= SUSPICIOUS_DISCOUNT:
        extra.append("Ungewöhnlich günstig: Beschreibung und Verkäufer genau prüfen.")
    if bargain.details is not None:
        extra += filter(None, [bargain.details.shipping, bargain.details.seller])
    extra.append("Zum Vergleich:")
    extra += [
        f"- {format_price(o.price)}, {when(o)}, {o.title[:60]}" for o in ref.offers[:3]
    ]
    return format_message(name, bargain.listing, bargain.reason, extra)
