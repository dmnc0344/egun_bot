"""Speichert in SQLite Meldungen, Preishistorie und Einordnungen des Sprachmodells."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .labels import Check, Label

KEEP_DAYS = 180


@dataclass(frozen=True)
class Ended:
    """Ein Vergleichsangebot: verkauft oder nur zu diesem Preis angeboten."""

    item_id: str
    title: str
    condition: str
    price: Decimal
    sold: bool
    ended_at: datetime


class Store:
    def __init__(self, path: Path | str, dry_run: bool = False):
        self.dry_run = dry_run  # Meldungen weder prüfen noch merken
        self.db = sqlite3.connect(path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS last_sent ("
            "search TEXT, item_id TEXT, reason TEXT, price TEXT, sent_at TEXT, "
            "PRIMARY KEY (search, item_id, reason))"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS ended ("
            "market TEXT, item_id TEXT, title TEXT, condition TEXT, price TEXT, "
            "sold INTEGER, ended_at INTEGER, PRIMARY KEY (market, item_id))"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS labels ("
            "spec TEXT, item_id TEXT, data TEXT, PRIMARY KEY (spec, item_id))"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS checks ("
            "spec TEXT, item_id TEXT, data TEXT, PRIMARY KEY (spec, item_id))"
        )
        # Telegram erlaubt je Knopf nur 64 Byte. Der Knopf enthält deshalb nur die id.
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS models ("
            "id INTEGER PRIMARY KEY, market TEXT, key TEXT, name TEXT, "
            "hidden INTEGER DEFAULT 0, UNIQUE (market, key))"
        )
        self.db.commit()

    def was_last_sent(self, search: str, item_id: str, reason: str, price: str) -> bool:
        if self.dry_run:
            return False
        row = self.db.execute(
            "SELECT 1 FROM last_sent WHERE search=? AND item_id=? AND reason=? AND price=?",
            (search, item_id, reason, price),
        ).fetchone()
        return row is not None

    def mark_sent(self, search: str, item_id: str, reason: str, price: str, now: datetime) -> None:
        if self.dry_run:
            return
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO last_sent VALUES (?, ?, ?, ?, ?)",
                (search, item_id, reason, price, now.isoformat()),
            )

    def cleanup(self, now: datetime) -> None:
        with self.db:
            self.db.execute(
                "DELETE FROM last_sent WHERE sent_at < ?",
                ((now - timedelta(days=KEEP_DAYS)).isoformat(),),
            )

    def add_ended(self, market: str, offers: Iterable[Ended]) -> None:
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO ended VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (market, o.item_id, o.title, o.condition, str(o.price), o.sold,
                     int(o.ended_at.timestamp()))
                    for o in offers
                ],
            )

    def ended_ids(self, market: str) -> set[str]:
        return {r[0] for r in self.db.execute(
            "SELECT item_id FROM ended WHERE market=?", (market,))}

    def ended(self, market: str, since: datetime) -> list[Ended]:
        rows = self.db.execute(
            "SELECT item_id, title, condition, price, sold, ended_at FROM ended "
            "WHERE market=? AND ended_at>=? ORDER BY ended_at DESC",
            (market, int(since.timestamp())),
        )
        return [
            Ended(i, t, c, Decimal(p), bool(s), datetime.fromtimestamp(e, timezone.utc))
            for i, t, c, p, s, e in rows
        ]

    def add_labels(self, spec: str, labels: dict[str, Label]) -> None:
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO labels VALUES (?, ?, ?)",
                [(spec, i, json.dumps(asdict(label))) for i, label in labels.items()],
            )

    def labels(self, spec: str) -> dict[str, Label]:
        rows = self.db.execute("SELECT item_id, data FROM labels WHERE spec=?", (spec,))
        return {item_id: Label(**json.loads(data)) for item_id, data in rows}

    def add_check(self, spec: str, item_id: str, check: Check) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO checks VALUES (?, ?, ?)",
                (spec, item_id, json.dumps(asdict(check))),
            )

    def check(self, spec: str, item_id: str) -> Check | None:
        row = self.db.execute(
            "SELECT data FROM checks WHERE spec=? AND item_id=?", (spec, item_id)
        ).fetchone()
        return Check(**json.loads(row[0])) if row else None

    def model_id(self, market: str, key: str, name: str) -> int:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO models (market, key, name) VALUES (?, ?, ?)",
                (market, key, name),
            )
        return self.db.execute(
            "SELECT id FROM models WHERE market=? AND key=?", (market, key)
        ).fetchone()[0]

    def set_hidden(self, model_id: int, hidden: bool) -> str | None:
        """Blendet ein Modell aus oder ein und gibt seinen Namen zurück."""
        with self.db:
            self.db.execute("UPDATE models SET hidden=? WHERE id=?", (hidden, model_id))
        row = self.db.execute("SELECT name FROM models WHERE id=?", (model_id,)).fetchone()
        return row[0] if row else None

    def hidden(self, market: str) -> set[str]:
        return {r[0] for r in self.db.execute(
            "SELECT key FROM models WHERE market=? AND hidden=1", (market,))}

    def close(self) -> None:
        self.db.close()
