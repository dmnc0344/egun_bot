"""Parser-Tests. Das HTML bildet den Aufbau der eGun-Trefferliste nach."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from egun_bot.egun import EgunClient, ParseError, parse_page, parse_price, search_params
from egun_bot.models import Search

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)


def card(number, label, price, extra="", ends=NOW, legal=""):
    return f"""<div class="list-item list-item--featured">
<a class="list-item__link" href="/item/{number}/ein-titel"><span class="list-item__title">
<span class="list-item__title-text" lang="de">  Glas &amp; Schiene
   8x56 </span><span class="list-item__tags">{legal}</span></span>
<span class="list-item__price-line"><span class="list-item__price-label">{label}</span>
<span class="list-item__price">{price}</span>{extra}</span>
<span class="list-item__ends" data-ends="{int(ends.timestamp())}">1 Std</span></a></div>"""


def nav(href):
    return (f'<nav class="pagination"><a class="pagination__step" href="/zurueck">« Zurück</a>'
            f'<a class="pagination__step" href="{href}">Weiter »</a></nav>')


def test_fixed_price_auction_and_combined():
    ewb = '<span class="badge badge--legal" title="EWB erforderlich">EWB</span>'
    html = (card(1, "Sofortkauf", "1.179,00 €", legal=ewb + ewb)
            + card(2, "Aktuelles Gebot", "61,50 €")
            + card(3, "Startpreis", "125,00 €",
                   '<span class="list-item__buynow">Sofortkauf 225,00 €</span>'))
    (a, b, c), next_url = parse_page(html)
    assert (a.price, a.buy_now, a.permit) == (None, Decimal(1179), "EWB erforderlich")
    assert (b.price, b.buy_now, b.permit) == (Decimal("61.5"), None, "")
    assert (c.price, c.buy_now) == (Decimal(125), Decimal(225))
    assert a.title == "Glas & Schiene 8x56"
    assert a.url == "https://www.egun.de/item/1"
    assert a.ends_at == NOW and next_url is None


def test_empty_result_differs_from_changed_layout():
    assert parse_page("<p>Keine Artikel gefunden.</p>") == ([], None)
    with pytest.raises(ParseError):
        parse_page("<p>Wartungsarbeiten</p>")
    with pytest.raises(ParseError):
        parse_page('<div class="list-item">neuer Aufbau</div>')


def test_one_broken_card_is_skipped():
    listings, _ = parse_page('<div class="list-item">?</div>' + card(1, "Sofortkauf", "5 €"))
    assert [x.item_id for x in listings] == ["1"]


def test_parse_price():
    assert parse_price("28.000,00 €") == 28000
    assert parse_price("1.234.567,8 €") == Decimal("1234567.8")
    with pytest.raises(ValueError):
        parse_price("auf Anfrage")


def test_price_limit_is_rounded_up():
    s = Search("a", "büchse", max_buy_now=Decimal("249.90"), max_bid=Decimal(100))
    assert search_params(s)["maxprice"] == "250"


class FakeSession:
    def __init__(self, pages):
        self.pages, self.urls, self.headers = pages, [], {}

    def get(self, url, params=None, timeout=None):
        self.urls.append(url)
        text = self.pages[len(self.urls) - 1]
        return type("R", (), {"text": text, "raise_for_status": lambda self: None})()


def client(session, sleeps):
    return EgunClient(session=session, sleep=sleeps.append, clock=lambda: NOW)


PAGES = [card(1, "Startpreis", "1 €", ends=NOW + timedelta(days=1)) + nav("/search?page=2"),
         card(2, "Sofortkauf", "1 €", ends=NOW + timedelta(days=2))]


def test_follows_next_link_with_pause():
    session, sleeps = FakeSession(PAGES), []
    result = client(session, sleeps).search(Search("a", "x", max_buy_now=Decimal(5)))
    assert [x.item_id for x in result] == ["1", "2"]
    assert session.urls == ["https://www.egun.de/search", "https://www.egun.de/search?page=2"]
    assert len(sleeps) == 1


def test_auction_only_search_stops_after_time_window():
    session = FakeSession(PAGES)
    client(session, []).search(Search("a", "x", max_bid=Decimal(5)))
    assert len(session.urls) == 1
