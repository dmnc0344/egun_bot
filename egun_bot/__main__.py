"""Kommandozeile: python -m egun_bot --help"""

from __future__ import annotations

import argparse
import logging
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .bot import Bot
from .config import Config, ConfigError, load_config
from .egun import EgunClient
from .labels import Claude, ModelAccessError
from .market import MarketWatch
from .store import Store
from .telegram import Telegram, TelegramError

log = logging.getLogger("egun_bot")


def load_env(path: Path) -> None:
    """Liest NAME=WERT-Zeilen. Bereits gesetzte Umgebungsvariablen haben Vorrang."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and not name.lstrip().startswith("#"):
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def require_env(name: str) -> str:
    if not (value := os.environ.get(name)):
        raise ConfigError(f"{name} fehlt. Bitte in der Datei .env eintragen.")
    return value


def market_watches(config: Config, client: EgunClient, store: Store) -> list[MarketWatch]:
    if not config.markets:
        return []
    require_env("ANTHROPIC_API_KEY")
    claude = Claude(config.model)
    # Zwei Abstände, damit die letzte Meldung nicht zwischen zwei Durchläufe fällt.
    final = 2 * config.interval_minutes
    return [MarketWatch(m, client, claude, store, final) for m in config.markets]


def listen(telegram: Telegram, bot: Bot, seconds: float) -> None:
    """Verarbeitet bis zum nächsten Durchlauf Knopfdrücke in Telegram."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        try:
            for action in telegram.presses(min(50, math.ceil(left))):
                bot.handle(action)
        except TelegramError as exc:
            log.warning("Knopfdrücke nicht abrufbar: %s", exc)
            time.sleep(min(30, max(0, end - time.monotonic())))


def run(args: argparse.Namespace) -> None:
    load_env(args.config.resolve().parent / ".env")
    if args.chat_id:
        chats = Telegram(require_env("TELEGRAM_BOT_TOKEN")).chats()
        for chat, name in chats.items():
            print(f"TELEGRAM_CHAT_ID={chat}   ({name})")
        if not chats:
            print("Keine Nachricht gefunden. Schreibe deinem Bot zuerst etwas in Telegram.")
        return

    if args.market:
        config = load_config(args.config)
        if not config.markets:
            raise ConfigError("In der Konfiguration ist kein [[market]] definiert")
        for watch in market_watches(config, EgunClient(), Store(config.database)):
            print(watch.report(datetime.now(timezone.utc)), end="\n\n")
        return

    if args.dry_run:
        telegram = None

        def send(text, buttons=()):
            print(f"{text}\n")
    else:
        telegram = Telegram(require_env("TELEGRAM_BOT_TOKEN"), require_env("TELEGRAM_CHAT_ID"))
        send = telegram.send
    if args.test_telegram:
        send("Test: Der eGun-Beobachter kann dir Nachrichten senden.")
        return

    config = load_config(args.config)
    # Der Probelauf nutzt dieselbe Datenbank, damit Einordnungen nicht doppelt bezahlt werden.
    store = Store(config.database, dry_run=args.dry_run)
    client = EgunClient()
    bot = Bot(config.searches, client.search, send, store,
              markets=market_watches(config, client, store))
    while True:
        log.info("Durchlauf beendet, %d Meldungen", bot.run_once())
        if args.once or args.dry_run:
            return
        listen(telegram, bot, config.interval_minutes * 60)


def main() -> int:
    parser = argparse.ArgumentParser(prog="egun_bot", description="Beobachtet eGun-Suchen.")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="nur ein Durchlauf")
    mode.add_argument("--dry-run", action="store_true",
                      help="ein Durchlauf, Meldungen nur anzeigen statt senden")
    mode.add_argument("--market", action="store_true",
                      help="Marktübersicht mit üblichen Preisen je Modell anzeigen")
    mode.add_argument("--chat-id", action="store_true", help="eigene Telegram-Chat-ID anzeigen")
    mode.add_argument("--test-telegram", action="store_true", help="Testnachricht senden")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        run(args)
    except (ConfigError, ModelAccessError, TelegramError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
