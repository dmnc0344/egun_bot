"""Ablaufsteuerung: suchen, bewerten, melden."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from .models import Listing, Search
from .rules import BUY_NOW, matches
from .store import Store
from .telegram import TelegramError

log = logging.getLogger("egun_bot")
BERLIN = ZoneInfo("Europe/Berlin")
FAILURES_BEFORE_WARNING = 3


class Bot:
    def __init__(
        self,
        searches: tuple[Search, ...],
        fetch: Callable[[Search], list[Listing]],
        send: Callable[[str], None],
        store: Store,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self.searches = searches
        self.fetch = fetch
        self.send = send
        self.store = store
        self.clock = clock
        self.failures = {search.name: 0 for search in searches}
        self.warned: set[str] = set()

    def run_once(self) -> int:
        """Führt alle Suchen einmal aus und gibt die Zahl der Meldungen zurück."""
        sent = 0
        for search in self.searches:
            try:
                listings = self.fetch(search)
            except Exception as exc:  # Eine defekte Suche darf die anderen nicht stoppen.
                log.exception("Suche %r fehlgeschlagen", search.name)
                self._record_failure(search, exc)
                continue
            self.failures[search.name] = 0
            self.warned.discard(search.name)
            log.info("Suche %r: %d Angebote", search.name, len(listings))
            sent += self._notify(search, listings)
        self.store.cleanup(self.clock())
        return sent

    def _notify(self, search: Search, listings: list[Listing]) -> int:
        sent = 0
        now = self.clock()
        for listing in listings:
            for reason in matches(listing, search, now):
                # Sofortkauf: Neue Meldung, wenn der Preis vom zuletzt gemeldeten abweicht.
                # Auktion: nur eine Meldung, nicht eine je Gebot.
                price = str(listing.buy_now) if reason == BUY_NOW else ""
                if self.store.was_last_sent(search.name, listing.item_id, reason, price):
                    continue
                try:
                    self.send(format_message(search, listing, reason))
                except TelegramError as exc:
                    # Nicht als gemeldet markieren: Der nächste Lauf versucht es erneut.
                    log.error("Meldung nicht zugestellt: %s", exc)
                    return sent
                self.store.mark_sent(search.name, listing.item_id, reason, price, now)
                sent += 1
        return sent

    def _record_failure(self, search: Search, exc: Exception) -> None:
        self.failures[search.name] += 1
        if self.failures[search.name] < FAILURES_BEFORE_WARNING or search.name in self.warned:
            return
        try:
            self.send(
                f"Warnung: Die Suche \"{search.name}\" ist {self.failures[search.name]}-mal "
                f"in Folge fehlgeschlagen ({type(exc).__name__}). Details stehen im Protokoll."
            )
        except TelegramError as error:
            log.error("Warnung nicht zugestellt: %s", error)
        else:
            self.warned.add(search.name)


def format_price(value: Decimal | None) -> str:
    if value is None:
        return "unbekannt"
    text = f"{value:,.2f}"
    return text.replace(",", " ").replace(".", ",").replace(" ", ".") + " EUR"


def format_message(search: Search, listing: Listing, reason: str) -> str:
    if reason == BUY_NOW:
        head, price = "Sofortkauf unter Preisgrenze", f"Sofortkauf: {format_price(listing.buy_now)}"
    else:
        head, price = "Auktion endet bald", f"Aktueller Preis: {format_price(listing.price)}"
    lines = [f"{head} ({search.name})", listing.title, price]
    if listing.ends_at is not None:
        lines.append(f"Ende: {listing.ends_at.astimezone(BERLIN):%d.%m.%Y %H:%M} Uhr")
    if listing.permit:
        lines.append(listing.permit)
    return "\n".join([*lines, listing.url])
