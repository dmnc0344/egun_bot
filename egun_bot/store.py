"""Merkt sich in SQLite die jeweils letzte Meldung, auch über Neustarts hinweg."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

KEEP_DAYS = 180


class Store:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS last_sent ("
            "search TEXT, item_id TEXT, reason TEXT, price TEXT, sent_at TEXT, "
            "PRIMARY KEY (search, item_id, reason))"
        )
        self.db.commit()

    def was_last_sent(self, search: str, item_id: str, reason: str, price: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM last_sent WHERE search=? AND item_id=? AND reason=? AND price=?",
            (search, item_id, reason, price),
        ).fetchone()
        return row is not None

    def mark_sent(self, search: str, item_id: str, reason: str, price: str, now: datetime) -> None:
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

    def close(self) -> None:
        self.db.close()
