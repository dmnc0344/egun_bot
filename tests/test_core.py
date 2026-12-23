from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
import requests

from egun_bot.bot import Bot
from egun_bot.config import ConfigError, load_config
from egun_bot.models import Listing, Search
from egun_bot.rules import BUY_NOW, ENDING, matches
from egun_bot.store import Store
from egun_bot.telegram import Telegram, TelegramError
from egun_bot.text import format_price

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
SEARCH = Search("Glas", "zielfernrohr", max_buy_now=Decimal(500), max_bid=Decimal(300))


def item(**kw):
    base = dict(item_id="1", title="Zielfernrohr 3-12x56", url="https://example.invalid/1")
    return Listing(**{**base, **kw})


def test_buy_now_at_limit_matches_and_above_does_not():
    assert matches(item(buy_now=Decimal(500)), SEARCH, NOW) == [BUY_NOW]
    assert matches(item(buy_now=Decimal("500.01")), SEARCH, NOW) == []


def test_low_bid_only_counts_shortly_before_end():
    assert matches(item(price=Decimal(1), ends_at=NOW + timedelta(days=5)), SEARCH, NOW) == []
    assert matches(item(price=Decimal(1), ends_at=NOW + timedelta(minutes=30)), SEARCH, NOW) == [ENDING]
    assert matches(item(price=Decimal(1), ends_at=NOW - timedelta(minutes=1)), SEARCH, NOW) == []
    assert matches(item(price=Decimal(1)), SEARCH, NOW) == []


def test_word_filters_and_min_price():
    s = Search("x", "x", max_buy_now=Decimal(500), min_price=Decimal(50),
               must_contain=("3-12",), exclude=("DEFEKT",))
    assert matches(item(buy_now=Decimal(100)), s, NOW) == [BUY_NOW]
    assert matches(item(buy_now=Decimal(10)), s, NOW) == []
    assert matches(item(title="Zielfernrohr 3-12x56 defekt", buy_now=Decimal(100)), s, NOW) == []
    assert matches(item(title="Zielfernrohr 4x32", buy_now=Decimal(100)), s, NOW) == []


def make_bot(listings, send, path=":memory:"):
    return Bot((SEARCH,), lambda s: listings, lambda t, b: send(t), Store(path), clock=lambda: NOW)


def test_no_duplicates_across_restart_but_price_drop_is_reported(tmp_path):
    out = []
    db = tmp_path / "s.sqlite3"
    assert make_bot([item(buy_now=Decimal(450))], out.append, db).run_once() == 1
    assert make_bot([item(buy_now=Decimal(450))], out.append, db).run_once() == 0
    assert make_bot([item(buy_now=Decimal(400))], out.append, db).run_once() == 1


def test_price_returning_to_earlier_value_is_reported_again():
    listings, out = [], []
    bot = make_bot(listings, out.append)
    counts = []
    for price in (450, 400, 400, 450, 400):
        listings[:] = [item(buy_now=Decimal(price))]
        counts.append(bot.run_once())
    assert counts == [1, 1, 0, 1, 1]


def test_failed_delivery_is_retried():
    def broken(text):
        raise TelegramError("x")
    out = []
    bot = make_bot([item(buy_now=Decimal(450))], broken)
    assert bot.run_once() == 0
    bot.send = lambda text, buttons: out.append(text)
    assert bot.run_once() == 1


def test_failing_search_warns_once_and_does_not_stop_others():
    good = Search("gut", "x", max_buy_now=Decimal(500))
    def fetch(s):
        if s is SEARCH:
            raise RuntimeError("kaputt")
        return [item(buy_now=Decimal(1))]
    out = []
    bot = Bot((SEARCH, good), fetch, lambda t, b: out.append(t), Store(":memory:"), clock=lambda: NOW)
    for _ in range(5):
        bot.run_once()
    assert len([m for m in out if m.startswith("Warnung")]) == 1
    assert len(out) == 2


def test_format_price():
    assert format_price(Decimal("1234.5")) == "1.234,50 EUR"


VALID = 'interval_minutes = 10\n[[search]]\nname = "a"\nquery = "b"\n'


def load(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


def test_config_valid(tmp_path):
    cfg = load(tmp_path, VALID + "max_buy_now = 249.90\n")
    assert cfg.searches[0].max_buy_now == Decimal("249.90")
    assert cfg.database == tmp_path / "egun_bot.sqlite3"


MARKET = '[[market]]\nname = "m"\nquery = "q"\nwanted = "Büchse"\n'


def test_market_config(tmp_path):
    cfg = load(tmp_path, MARKET)
    assert (cfg.markets[0].discount_percent, cfg.markets[0].min_sales) == (20, 3)
    for broken in ("[market]\nname = 'm'", MARKET + "discount_percent = 100",
                   MARKET + "ending_within_minutes = 5", MARKET.replace("wanted", "wantd"),
                   MARKET + MARKET, "interval_minutes = 10"):
        with pytest.raises(ConfigError):
            load(tmp_path, broken)


@pytest.mark.parametrize("extra", [
    "", "max_bidd = 5", 'max_bid = "5"', "max_bid = -1", "max_bid = nan", "max_bid = true",
    "max_bid = 5\nending_within_minutes = 15", 'max_bid = 5\nexclude = "defekt"',
])
def test_config_invalid(tmp_path, extra):
    with pytest.raises(ConfigError):
        load(tmp_path, VALID + extra)


def test_telegram_errors_do_not_leak_token():
    class Session:
        def post(self, url, **kw):
            raise requests.ConnectionError(url)
    with pytest.raises(TelegramError) as err:
        Telegram("GEHEIM", "1", session=Session()).send("x")
    assert "GEHEIM" not in str(err.value)
    assert err.value.__suppress_context__


def test_telegram_waits_on_rate_limit():
    class Response:
        def __init__(self, code, body):
            self.status_code, self._body = code, body
        def json(self):
            return self._body
    replies = [Response(429, {"ok": False, "parameters": {"retry_after": 7}}),
               Response(200, {"ok": True, "result": {}})]
    class Session:
        def post(self, url, **kw):
            return replies.pop(0)
    waits = []
    Telegram("t", "1", session=Session(), sleep=waits.append).send("x")
    assert waits == [7]


def test_buttons_and_presses():
    calls = []
    replies = {"sendMessage": {}, "answerCallbackQuery": True, "getUpdates": [
        {"update_id": 5, "callback_query": {
            "id": "a", "data": "hide:1", "message": {"chat": {"id": 42}}}},
        {"update_id": 6, "callback_query": {
            "id": "b", "data": "hide:2", "message": {"chat": {"id": 666}}}},
    ]}
    class Session:
        def post(self, url, json, timeout):
            method = url.rsplit("/", 1)[1]
            calls.append((method, json, timeout))
            response = type("R", (), {"status_code": 200})()
            response.json = lambda: {"ok": True, "result": replies[method]}
            return response
    telegram = Telegram("t", "42", session=Session())
    telegram.send("x", (("Ausblenden", "hide:1"),))
    assert calls[0][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "hide:1"
    assert telegram.presses(50) == ["hide:1"]  # fremder Chat wird ignoriert
    assert calls[1][2] > 50  # Verbindung bleibt länger offen als die Wartezeit
    telegram.presses(0)
    assert calls[-1][0] == "answerCallbackQuery" and calls[-2][1]["offset"] == 7
