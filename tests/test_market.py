import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest

from egun_bot.bot import Bot
from egun_bot.egun import parse_page
from egun_bot.labels import ClaudeLabeler, Label, LabelError
from egun_bot.market import MarketWatch, to_ended
from egun_bot.models import Listing, Market
from egun_bot.store import Store

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
MARKET = Market("Büchse", "6,5", "Büchse", min_price=Decimal(200), max_price=Decimal(2000))


def running(i, title, buy_now=None, price=None, hours=100):
    d = lambda v: None if v is None else Decimal(v)  # noqa: E731
    return Listing(str(i), title, f"https://example.invalid/{i}", d(price), d(buy_now),
                   NOW + timedelta(hours=hours))


def sold(i, title, price, days=5, outcome="sold"):
    return Listing(str(i), title, "", None, Decimal(price), NOW - timedelta(days=days),
                   outcome=outcome)


class Client:
    def __init__(self, live, ended):
        self.live, self.pages, self.loaded = live, ended, 0

    def running(self, market):
        return self.live

    def ended(self, market):
        for page in self.pages:
            self.loaded += 1
            yield page


class Labeler:
    """Titelformat: Modell|Zustand[|extras]. "?" bedeutet nicht relevant."""

    def __init__(self):
        self.titles = []

    def __call__(self, wanted, items, known):
        self.titles += [t for t, _ in items]
        result = {}
        for nr, (title, _) in enumerate(items):
            model, condition, *extras = title.split("|")
            result[nr] = Label(model != "?", model, condition, bool(extras))
        return result


def watch(live, *pages, labeler=None, market=MARKET, store=None):
    return MarketWatch(market, Client(live, pages), labeler or Labeler(),
                       store or Store(":memory:"), "modell")


USED = [sold(i, "B14|used", p) for i, p in enumerate((900, 1000, 1100))]


def test_bargain_below_median_of_sales():
    live = [running(10, "B-14|used", buy_now=800), running(11, "B14|used", buy_now=801)]
    [b] = watch(live, USED).bargains(NOW)
    assert (b.listing.item_id, b.reference.price, b.reference.from_sales) == ("10", 1000, True)
    assert b.discount == 20


def test_used_offer_is_never_compared_with_new_prices():
    new = [sold(i, "B14|new", 1000) for i in range(3)]
    assert watch([running(10, "B14|used", buy_now=500)], new).bargains(NOW) == []
    assert watch([running(10, "B14|unknown", buy_now=500)], new).bargains(NOW) == []
    assert len(watch([running(10, "B14|new", buy_now=500)], USED).bargains(NOW)) == 1


def test_other_models_extras_and_irrelevant_offers_do_not_count():
    live = [running(10, "B14|used", buy_now=500)]
    for title in ("T3x|used", "B14|used|extras", "?|used"):
        assert watch(live, [sold(i, title, 1000) for i in range(3)]).bargains(NOW) == []


def test_too_few_sales_fall_back_to_distinct_asking_prices():
    live = [running(10, "B14|used", buy_now=500)]
    same = [sold(i, "B14|used", 1000, outcome="unsold") for i in range(3)]
    assert watch(live, same).bargains(NOW) == []  # dreimal dasselbe Angebot
    distinct = [sold(i, t, 1000, outcome="unsold")
                for i, t in enumerate(("B14|used", "B 14|used", "B-14|used"))]
    [b] = watch(live, distinct).bargains(NOW)
    assert not b.reference.from_sales


def test_auction_counts_only_before_end_and_price_limit_applies():
    live = [running(10, "B14|used", price=300, hours=50), running(11, "B14|used", price=300, hours=0.5)]
    assert [b.listing.item_id for b in watch(live, USED).bargains(NOW)] == ["11"]
    expensive = [sold(i, "R8|used", 5000) for i in range(3)]
    assert watch([running(10, "R8|used", buy_now=2500)], expensive).bargains(NOW) == []


def test_labels_are_reused_and_cheap_items_never_sent():
    labeler, store = Labeler(), Store(":memory:")
    live = [running(10, "B14|used", buy_now=800), running(11, "Patronen", buy_now=50)]
    for _ in range(2):  # zweiter Durchgang entspricht einem Neustart
        watch(live, [*USED, sold(9, "Hülsen", 20)], labeler=labeler, store=store).bargains(NOW)
    assert sorted(labeler.titles) == ["B14|used"] * 4


def test_history_stops_at_known_page_and_refreshes_daily():
    store = Store(":memory:")
    first = watch([], USED, [sold(50, "B14|used", 700)], store=store)
    first.bargains(NOW)
    assert first._client.loaded == 2
    first.bargains(NOW + timedelta(hours=1))
    assert first._client.loaded == 2
    first.bargains(NOW + timedelta(hours=25))
    assert first._client.loaded == 3


def test_failing_labeler_is_reported_but_not_retried_forever():
    calls = []
    def broken(*args):
        calls.append(1)
        raise LabelError("x")
    w = watch([], USED, labeler=broken)
    for _ in range(2):
        with pytest.raises(LabelError):
            w.bargains(NOW)
    assert w.bargains(NOW) == [] and len(calls) == 2


def test_message_and_report():
    out, store = [], Store(":memory:")
    w = watch([running(10, "B14|used", buy_now=450)], USED, store=store)
    bot = Bot((), None, out.append, store, clock=lambda: NOW, markets=[w])
    assert (bot.run_once(), bot.run_once()) == (1, 0)
    assert "Üblicher Preis für B14: 1.000,00 EUR (aus 3 Verkäufen)" in out[0]
    assert "Ersparnis: 55 %" in out[0] and "Ungewöhnlich günstig" in out[0]
    assert "- 900,00 EUR, verkauft 05.01.2026, B14|used" in out[0]
    report = w.report(NOW)
    assert "Verkauft, gebraucht: 3-mal, mittlerer Preis 1.000,00 EUR" in report
    assert "günstigstes 450,00 EUR" in report


def card(line, badge=""):
    return (f'<div class="list-item"><a class="list-item__link" href="/item/1/x">'
            f'<span class="list-item__title-text">T</span>{badge}{line}'
            f'<span class="list-item__ends" data-ends="1">beendet</span></a></div>')


@pytest.mark.parametrize("line,expected", [
    ('<i class="list-item__price-label">Startpreis</i><i class="list-item__price">700,00 €</i>'
     '<i class="list-item__buynow">Sofortkauf 800,00 €</i>'
     '<i class="list-item__outcome list-item__outcome--sold">verkauft</i>', (800, True)),
    ('<i class="list-item__price-label">Sofortkauf</i><i class="list-item__price">900,00 €</i>'
     '<i class="list-item__outcome">nicht verkauft</i>', (900, False)),
    ('<i class="list-item__price-label">Aktuelles Gebot</i><i class="list-item__price">715,00 €</i>'
     '<i class="list-item__bidstate--has">14 Gebote</i>', (715, True)),
    ('<i class="list-item__price-label">Sofortkauf</i><i class="list-item__price">2.010,00 €</i>'
     '<i class="list-item__haggle">oder Preisvorschlag</i>'
     '<i class="list-item__outcome list-item__outcome--sold">verkauft</i>', None),
])
def test_outcome_of_ended_offers(line, expected):
    [x], _ = parse_page(card(line, '<i class="badge--condition">Neuware</i>'))
    result = to_ended(x)
    assert x.condition == "Neuware"
    assert (result and (result.price, result.sold)) == expected


def claude(text, stop="end_turn", model="claude-opus-5-6"):
    calls = []
    def create(**kw):
        calls.append(kw)
        return NS(stop_reason=stop, content=[NS(type="thinking"), NS(type="text", text=text)],
                  usage=NS(input_tokens=1, output_tokens=1))
    client = NS(beta=NS(messages=NS(create=create)))
    return ClaudeLabeler(model, client), calls


def test_claude_labeler():
    entry = {"nr": 0, "relevant": True, "model": " Bergara B-14 ", "condition": "new", "extras": False}
    labeler, calls = claude(json.dumps({"items": [entry, {**entry, "nr": 7}]}))
    result = labeler("Büchse", [("Titel", "Neuware")], [])
    assert list(result) == [0] and result[0].key == "bergarab14"
    assert "Preis" not in calls[0]["messages"][0]["content"] and calls[0]["fallbacks"] == "default"
    haiku, calls = claude('{"items": []}', model="claude-haiku-5-5")
    haiku("x", [("t", "")], [])
    assert "fallbacks" not in calls[0]
    for bad in (claude("{}")[0], claude("kaputt")[0], claude("", stop="refusal")[0]):
        with pytest.raises(LabelError):
            bad("x", [("t", "")], [])
