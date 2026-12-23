import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest

from egun_bot.bot import Bot
from egun_bot.egun import ParseError, parse_details, parse_page
from egun_bot.labels import Check, Claude, Label, LabelError, ModelAccessError
from egun_bot.market import MarketWatch, to_ended
from egun_bot.models import Details, Listing, Market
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

    def details(self, item_id):
        return Details("Text", "Zustand: gut", "Versandkosten: ab 8,50 €", "privat, 98 % positiv")


GOOD = Check(True, False, "unknown", False, [], "Guter Zustand.")


class FakeClaude:
    """Titelformat: Modell|Zustand[|extras]. "?" bedeutet nicht relevant."""

    model = "modell"

    def __init__(self, check=GOOD):
        self.titles, self.checked, self.result = [], [], check

    def check(self, wanted, model, title, details):
        self.checked.append(title)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def label(self, wanted, items, known):
        self.titles += [t for t, _ in items]
        result = {}
        for nr, (title, _) in enumerate(items):
            model, condition, *extras = title.split("|")
            result[nr] = Label(model != "?", model, condition, bool(extras))
        return result


def watch(live, *pages, claude=None, market=MARKET, store=None):
    return MarketWatch(market, Client(live, pages), claude or FakeClaude(),
                       store or Store(":memory:"))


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
    claude, store = FakeClaude(), Store(":memory:")
    live = [running(10, "B14|used", buy_now=800), running(11, "Patronen", buy_now=50)]
    for _ in range(2):  # zweiter Durchgang entspricht einem Neustart
        watch(live, [*USED, sold(9, "Hülsen", 20)], claude=claude, store=store).bargains(NOW)
    assert sorted(claude.titles) == ["B14|used"] * 4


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
    class Broken(FakeClaude):
        def label(self, *args):
            calls.append(1)
            raise LabelError("x")
    w = watch([], USED, claude=Broken())
    for _ in range(2):
        with pytest.raises(LabelError):
            w.bargains(NOW)
    assert w.bargains(NOW) == [] and len(calls) == 2


def test_message_and_report():
    out, store = [], Store(":memory:")
    w = watch([running(10, "B14|used", buy_now=450)], USED, store=store)
    bot = Bot((), None, lambda t, b: out.append(t), store, clock=lambda: NOW, markets=[w])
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
    return Claude(model, client), calls


def test_claude_labeler():
    entry = {"nr": 0, "relevant": True, "model": " Bergara B-14 ", "condition": "new", "extras": False}
    labeler, calls = claude(json.dumps({"items": [entry, {**entry, "nr": 7}]}))
    result = labeler.label("Büchse", [("Titel", "Neuware")], [])
    assert list(result) == [0] and result[0].key == "bergarab14"
    assert "Preis" not in calls[0]["messages"][0]["content"] and calls[0]["fallbacks"] == "default"
    haiku, calls = claude('{"items": []}', model="claude-haiku-5-5")
    haiku.label("x", [("t", "")], [])
    assert "fallbacks" not in calls[0]
    for bad in (claude("{}")[0], claude("kaputt")[0], claude("", stop="refusal")[0]):
        with pytest.raises(LabelError):
            bad.label("x", [("t", "")], [])


def test_claude_check_reads_description():
    data = {"matches": True, "broken": False, "condition": "used", "extras": False,
            "problems": ["Schaft gerissen"], "summary": "Gebraucht."}
    client, calls = claude(json.dumps(data))
    check = client.check("Büchse", "B14", "Titel", Details("Der Schaft ist gerissen", "Zustand: x"))
    assert check == Check(**data)
    assert "Der Schaft ist gerissen" in calls[0]["messages"][0]["content"]


NEW = [sold(i, "B14|new", 1000) for i in range(3)]


@pytest.mark.parametrize("check,count", [
    (GOOD, 1),
    (Check(False, False, "unknown", False, [], ""), 0),  # anderes Produkt
    (Check(True, True, "unknown", False, [], ""), 0),  # defekt
    (Check(True, False, "used", False, [], ""), 0),  # doch gebraucht, nur Neupreise bekannt
])
def test_description_can_reject_bargain(check, count):
    live = [running(10, "B14|new", buy_now=700)]
    assert len(watch(live, NEW, claude=FakeClaude(check)).bargains(NOW)) == count


def test_check_is_paid_once_and_only_for_candidates():
    claude, store = FakeClaude(), Store(":memory:")
    live = [running(10, "B14|used", buy_now=800), running(11, "B14|used", buy_now=990)]
    for _ in range(2):
        watch(live, USED, claude=claude, store=store).bargains(NOW)
    assert len(claude.checked) == 1


def test_unreadable_description_is_reported_with_note():
    out, store = [], Store(":memory:")
    w = watch([running(10, "B14|used", buy_now=700)], USED,
              claude=FakeClaude(LabelError("x")), store=store)
    Bot((), None, lambda t, b: out.append(t), store, clock=lambda: NOW, markets=[w]).run_once()
    assert "Beschreibung konnte nicht geprüft werden" in out[0]


def test_scattered_prices_need_more_than_distance_to_median():
    prices = [sold(i, "B14|used", p) for i, p in enumerate((500, 600, 1000, 1100, 1200))]
    live = [running(10, "B14|used", buy_now=750), running(11, "B14|used", buy_now=600)]
    assert [b.listing.item_id for b in watch(live, prices).bargains(NOW)] == ["11"]


def test_auction_is_reported_twice_with_maximum_bid():
    out, store, now = [], Store(":memory:"), [NOW]
    w = watch([running(10, "B14|used", price=300, hours=0.75)], USED, store=store)
    bot = Bot((), None, lambda t, b: out.append(t), store, clock=lambda: now[0], markets=[w])
    for minutes in (0, 10, 30, 40):
        now[0] = NOW + timedelta(minutes=minutes)
        bot.run_once()
    assert [t.split(" (")[0] for t in out] == ["Auktion endet bald", "Auktion endet in Kürze"]
    assert "bis zu einem Gebot von 800,00 EUR" in out[0]


def test_hide_and_show_model():
    out, store = [], Store(":memory:")
    w = watch([running(10, "B14|used", buy_now=700)], USED, store=store)
    bot = Bot((), None, lambda t, b: out.append((t, b)), store, clock=lambda: NOW, markets=[w])
    bot.run_once()
    [(label, action)] = out[0][1]
    bot.handle(action)
    assert w.bargains(NOW) == [] and "(ausgeblendet)" in w.report(NOW)
    bot.handle(out[1][1][0][1])
    assert len(w.bargains(NOW)) == 1
    for nonsense in ("", "hide:x", "drop:1", "hide:99"):
        bot.handle(nonsense)
    assert len(out) == 3


def test_parse_details():
    d = parse_details("""<div class="item-details__pair">Zustand: Neu</div>
      <div class="item-details__pair">Versandkosten: ab 8,50 € (Details)</div>
      <div class="item-details__pair">Artikel-ID: 1</div>
      <div class="auction-seller__head"><button class="badge">privater Verkäufer</button></div>
      <p>Name <a class="auction-seller__score">(1417)</a></p>
      <a class="seller-positive-pct">98,1 % positive Bewertungen</a>
      <div class="auction-description__scroll"><style>x</style>Sehr <b>gut</b></div>""")
    assert d == Details("Sehr gut", "Zustand: Neu; Versandkosten: ab 8,50 € (Details)",
                        "Versandkosten: ab 8,50 €",
                        "privater Verkäufer, 98,1 % positive Bewertungen, 1417 Bewertungen")
    with pytest.raises(ParseError):
        parse_details("<p>Fehler</p>")


def test_few_known_sales_still_count_next_to_asking_prices():
    asks = [sold(i, t, p, outcome="unsold") for i, (t, p) in enumerate(
        (("B14|new", 1229), ("B 14|new", 1599), ("B-14|new", 1689)))]
    live = [running(10, "B14|new", buy_now=1199)]
    assert len(watch(live, asks).bargains(NOW)) == 1
    assert watch(live, [*asks, sold(5, "B14|used", 705)]).bargains(NOW) == []


def test_outage_does_not_use_up_attempts():
    class Outage(FakeClaude):
        down = True

        def label(self, *args):
            if self.down:
                raise ConnectionError
            return super().label(*args)

    model = Outage()
    w = watch([running(10, "B14|used", buy_now=700)], USED, claude=model)
    for _ in range(5):
        with pytest.raises(ConnectionError):
            w.bargains(NOW)
    model.down = False
    assert len(w.bargains(NOW)) == 1


def test_rejected_api_key_gives_clear_error():
    import anthropic
    import httpx2

    def create(**kw):
        response = httpx2.Response(401, request=httpx2.Request("POST", "https://example.invalid"))
        raise anthropic.AuthenticationError("invalid x-api-key", response=response, body=None)
    client = Claude("claude-opus-5-6", NS(beta=NS(messages=NS(create=create))))
    with pytest.raises(ModelAccessError, match="ANTHROPIC_API_KEY"):
        client.label("x", [("t", "")], [])
