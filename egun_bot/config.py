"""Liest und prüft config.toml. Tippfehler führen zu einer klaren Fehlermeldung."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .models import Search

MIN_INTERVAL_MINUTES = 5


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    interval_minutes: int
    database: Path
    searches: tuple[Search, ...]


SEARCH_KEYS = {
    "name", "query", "max_buy_now", "max_bid", "ending_within_minutes",
    "min_price", "must_contain", "exclude",
}


def load_config(path: Path) -> Config:
    try:
        # parse_float=Decimal vermeidet Rundungsfehler bei Preisen.
        data = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    except FileNotFoundError:
        raise ConfigError(f"Konfigurationsdatei nicht gefunden: {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} ist kein gültiges TOML: {exc}") from None

    _reject_unknown(data, {"interval_minutes", "database", "search"}, "Hauptebene")
    interval = _integer(data, "interval_minutes", 10, "Hauptebene")
    if interval < MIN_INTERVAL_MINUTES:
        raise ConfigError(f"interval_minutes muss mindestens {MIN_INTERVAL_MINUTES} sein")

    entries = data.get("search", [])
    if not isinstance(entries, list) or not entries:
        raise ConfigError("Es ist keine Suche definiert ([[search]] fehlt)")
    searches = tuple(_search(entry, interval) for entry in entries)
    names = [s.name for s in searches]
    if len(set(names)) != len(names):
        raise ConfigError("Jede Suche braucht einen eindeutigen Namen")

    database = Path(data.get("database", "egun_bot.sqlite3"))
    # Relative Pfade gelten ab dem Ordner der Konfigurationsdatei.
    return Config(interval, path.resolve().parent / database, searches)


def _search(entry: dict, interval: int) -> Search:
    where = f"Suche {entry.get('name', '(ohne Namen)')!r}"
    _reject_unknown(entry, SEARCH_KEYS, where)
    for key in ("name", "query"):
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            raise ConfigError(f"{where}: {key} fehlt oder ist leer")

    search = Search(
        name=entry["name"].strip(),
        query=entry["query"].strip(),
        max_buy_now=_price(entry, "max_buy_now", where),
        max_bid=_price(entry, "max_bid", where),
        ending_within_minutes=_integer(entry, "ending_within_minutes", 60, where),
        min_price=_price(entry, "min_price", where),
        must_contain=_words(entry, "must_contain", where),
        exclude=_words(entry, "exclude", where),
    )
    if search.max_buy_now is None and search.max_bid is None:
        raise ConfigError(f"{where}: max_buy_now oder max_bid muss gesetzt sein")
    if search.max_bid is not None and search.ending_within_minutes < 2 * interval:
        # Sonst könnte eine Auktion zwischen zwei Abfragen unbemerkt enden.
        raise ConfigError(
            f"{where}: ending_within_minutes muss mindestens doppelt so groß sein "
            f"wie interval_minutes ({interval})"
        )
    return search


def _reject_unknown(data: dict, allowed: set[str], where: str) -> None:
    if unknown := sorted(set(data) - allowed):
        raise ConfigError(f"{where}: unbekannte Einstellung: {', '.join(unknown)}")


def _integer(data: dict, key: str, default: int, where: str) -> int:
    value = data.get(key, default)
    if type(value) is not int or value <= 0:
        raise ConfigError(f"{where}: {key} muss eine positive ganze Zahl sein")
    return value


def _price(data: dict, key: str, where: str) -> Decimal | None:
    value = data.get(key)
    if value is None:
        return None
    if type(value) not in (int, Decimal) or not Decimal(value).is_finite() or value <= 0:
        raise ConfigError(f"{where}: {key} muss eine positive Zahl sein, z. B. 250 oder 249.90")
    return Decimal(value)


def _words(data: dict, key: str, where: str) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(w, str) and w.strip() for w in value):
        raise ConfigError(f'{where}: {key} muss eine Liste von Texten sein, z. B. ["defekt"]')
    return tuple(value)
