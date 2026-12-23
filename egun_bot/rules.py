"""Entscheidet, ob ein Angebot ein Schnäppchen ist."""

from __future__ import annotations

from datetime import datetime, timedelta

from .models import Listing, Search

BUY_NOW = "buy_now"
ENDING = "ending"
FINAL = "final"  # zweite Meldung, unmittelbar vor dem Ende


def matches(listing: Listing, search: Search, now: datetime) -> list[str]:
    """Gibt die Gründe zurück, aus denen eine Meldung fällig ist (oft keine)."""
    if not title_allowed(listing.title, search.must_contain, search.exclude):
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


def title_allowed(title: str, must_contain: tuple[str, ...], exclude: tuple[str, ...]) -> bool:
    title = title.casefold()
    return all(w.casefold() in title for w in must_contain) and not any(
        w.casefold() in title for w in exclude
    )


def _in_range(value, maximum, search: Search) -> bool:
    if value is None or maximum is None or value > maximum:
        return False
    return search.min_price is None or value >= search.min_price
