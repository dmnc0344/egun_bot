"""Kommandozeile: python -m egun_bot --help"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from .bot import Bot
from .config import ConfigError, load_config
from .egun import EgunClient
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


def run(args: argparse.Namespace) -> None:
    load_env(args.config.resolve().parent / ".env")
    if args.chat_id:
        chats = Telegram(require_env("TELEGRAM_BOT_TOKEN")).chats()
        for chat, name in chats.items():
            print(f"TELEGRAM_CHAT_ID={chat}   ({name})")
        if not chats:
            print("Keine Nachricht gefunden. Schreibe deinem Bot zuerst etwas in Telegram.")
        return

    if args.dry_run:
        send = lambda text: print(f"{text}\n")  # noqa: E731
    else:
        send = Telegram(require_env("TELEGRAM_BOT_TOKEN"), require_env("TELEGRAM_CHAT_ID")).send
    if args.test_telegram:
        send("Test: Der eGun-Beobachter kann dir Nachrichten senden.")
        return

    config = load_config(args.config)
    store = Store(":memory:" if args.dry_run else config.database)
    bot = Bot(config.searches, EgunClient().search, send, store)
    while True:
        log.info("Durchlauf beendet, %d Meldungen", bot.run_once())
        if args.once or args.dry_run:
            return
        time.sleep(config.interval_minutes * 60)


def main() -> int:
    parser = argparse.ArgumentParser(prog="egun_bot", description="Beobachtet eGun-Suchen.")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="nur ein Durchlauf")
    mode.add_argument("--dry-run", action="store_true",
                      help="ein Durchlauf, Meldungen nur anzeigen, nichts senden oder speichern")
    mode.add_argument("--chat-id", action="store_true", help="eigene Telegram-Chat-ID anzeigen")
    mode.add_argument("--test-telegram", action="store_true", help="Testnachricht senden")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        run(args)
    except (ConfigError, TelegramError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
