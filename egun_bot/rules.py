"""Entscheidet, ob ein Angebot ein Schnäppchen ist."""

from __future__ import annotations

from datetime import datetime, timedelta

from .models import Listing, Search

BUY_NOW = "buy_now"
ENDING = "ending"


def matches(listing: Listing, search: Search, now: datetime) -> list[str]:
    """Gibt die Gründe zurück, aus denen eine Meldung fällig ist (oft keine)."""
    title = listing.title.casefold()
    if any(word.casefold() in title for word in search.exclude):
        return []
    if not all(word.casefold() in title for word in search.must_contain):
        return []
    if listing.ends_at is not None and listing.ends_at <= now:
        return []

    reasons = []
    if _in_range(listing.buy_now, search.max_buy_now, search):
        reasons.append(BUY_NOW)
    # Ein niedriges Gebot sagt Tage vor dem Ende nichts über den Endpreis aus.
    # Deshalb zählt es erst kurz vor Schluss.
    if (
        _in_range(listing.price, search.max_bid, search)
        and listing.ends_at is not None
        and listing.ends_at - now <= timedelta(minutes=search.ending_within_minutes)
    ):
        reasons.append(ENDING)
    return reasons


def _in_range(value, maximum, search: Search) -> bool:
    if value is None or maximum is None or value > maximum:
        return False
    return search.min_price is None or value >= search.min_price
