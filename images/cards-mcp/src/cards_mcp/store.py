"""SQLite: the price snapshot with its history, and the ledger."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from .models import Item, Settings

FIELDS = ("trend", "avg1", "avg7", "avg30")
HISTORY_DAYS = 90
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS prices (
  product_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  {", ".join(f"{f} REAL, {f}_holo REAL" for f in FIELDS)});
CREATE TABLE IF NOT EXISTS history (
  product_id INTEGER, day TEXT, avg1 REAL, PRIMARY KEY (product_id, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cards (product_id INTEGER PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS unknown_cards (product_id INTEGER PRIMARY KEY, day TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS watches (product_id INTEGER PRIMARY KEY, target TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS radar_sent (product_id INTEGER PRIMARY KEY, day TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL, at TEXT NOT NULL,
  action TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: Path):
        self.path = path
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def _read(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with closing(self._connect()) as db:
            return db.execute(sql, args).fetchall()

    def _write(self, sql: str, args: tuple = ()) -> None:
        with closing(self._connect()) as db, db:
            db.execute(sql, args)

    # Settings and metadata

    def meta(self, key: str) -> str | None:
        rows = self._read("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0]["value"] if rows else None

    def set_meta(self, key: str, value: str) -> None:
        self._write("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    def settings(self) -> Settings:
        return Settings.model_validate_json(self.meta("settings") or "{}")

    # Prices

    def load_prices(self, created: str, guides: list[dict], names: dict[int, str]) -> int:
        """Replace the snapshot and add today's row to the history of cards worth following."""
        columns = [f + suffix for f in FIELDS for suffix in ("", "_holo")]
        rows = [
            (g["idProduct"], names[g["idProduct"]])
            + tuple(g.get(c.replace("_", "-")) for c in columns)
            for g in guides
            if g["idProduct"] in names
        ]
        known = self._read("SELECT COUNT(*) AS n FROM prices")[0]["n"]
        if len(rows) < max(1, known // 2):
            raise ValueError(f"price file has {len(rows)} cards, had {known}: not loaded")
        day = created[:10]
        oldest = (date.fromisoformat(day) - timedelta(days=HISTORY_DAYS)).isoformat()
        # Wider than the band, so that a card has a history when it enters it.
        s = self.settings()
        band = (float(s.band_low) / 2, float(s.band_high) * 2)
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM prices")
            marks = ", ".join("?" * (len(columns) + 2))
            db.executemany(
                f"INSERT INTO prices (product_id, name, {', '.join(columns)}) VALUES ({marks})",
                rows,
            )
            db.execute(
                "INSERT OR REPLACE INTO history SELECT product_id, ?, avg1 FROM prices "
                "WHERE avg1 IS NOT NULL AND avg30 BETWEEN ? AND ?",
                (day, *band),
            )
            db.execute("DELETE FROM history WHERE day < ?", (oldest,))
            db.execute("INSERT OR REPLACE INTO meta VALUES ('prices_created', ?)", (created,))
        return len(rows)

    def price(self, product_id: int | None) -> dict | None:
        rows = self._read("SELECT * FROM prices WHERE product_id = ?", (product_id,))
        return dict(rows[0]) if rows else None

    def band(self, low: float, high: float) -> list[dict]:
        return [
            dict(r)
            for r in self._read("SELECT * FROM prices WHERE avg30 BETWEEN ? AND ?", (low, high))
        ]

    def history(self, days: int) -> dict[int, list[float]]:
        """The 1-day averages of the last `days` files, oldest first."""
        rows = self._read(
            "SELECT product_id, avg1 FROM history WHERE day IN "
            "(SELECT DISTINCT day FROM history ORDER BY day DESC LIMIT ?) ORDER BY day",
            (days,),
        )
        result: dict[int, list[float]] = {}
        for r in rows:
            result.setdefault(r["product_id"], []).append(r["avg1"])
        return result

    # Card identities, cached for good; unknown ones until the caller asks again

    def card(self, product_id: int) -> dict | None:
        rows = self._read("SELECT data FROM cards WHERE product_id = ?", (product_id,))
        return json.loads(rows[0]["data"]) if rows else None

    def save_card(self, product_id: int, card: dict) -> None:
        self._write("INSERT OR REPLACE INTO cards VALUES (?, ?)", (product_id, json.dumps(card)))

    def unknown_since(self, day: str) -> set[int]:
        rows = self._read("SELECT product_id FROM unknown_cards WHERE day >= ?", (day,))
        return {r["product_id"] for r in rows}

    def mark_unknown(self, product_id: int, day: str) -> None:
        self._write("INSERT OR REPLACE INTO unknown_cards VALUES (?, ?)", (product_id, day))

    # Radar

    def watches(self) -> dict[int, str]:
        return {r["product_id"]: r["target"] for r in self._read("SELECT * FROM watches")}

    def watch(self, product_id: int, target: str) -> None:
        self._write("INSERT OR REPLACE INTO watches VALUES (?, ?)", (product_id, target))

    def unwatch(self, product_id: int) -> None:
        self._write("DELETE FROM watches WHERE product_id = ?", (product_id,))

    def sent_since(self, day: str) -> set[int]:
        rows = self._read("SELECT product_id FROM radar_sent WHERE day >= ?", (day,))
        return {r["product_id"] for r in rows}

    def mark_sent(self, product_id: int, day: str) -> None:
        self._write("INSERT OR REPLACE INTO radar_sent VALUES (?, ?)", (product_id, day))

    # Ledger: the current state of each item, plus an event for every change

    def items(self) -> list[Item]:
        return [
            Item.model_validate_json(r["data"])
            for r in self._read("SELECT * FROM items ORDER BY id")
        ]

    def item(self, item_id: int) -> Item:
        rows = self._read("SELECT data FROM items WHERE id = ?", (item_id,))
        if not rows:
            raise ValueError(f"no item {item_id}")
        return Item.model_validate_json(rows[0]["data"])

    def add_items(self, items: list[Item]) -> list[Item]:
        saved = []
        with closing(self._connect()) as db, db:
            for item in items:
                item_id = db.execute("INSERT INTO items (data) VALUES ('{}')").lastrowid
                item = item.model_copy(update={"id": item_id})
                self._save(db, item, "purchase")
                saved.append(item)
        return saved

    def save_item(self, item: Item, action: str) -> None:
        with closing(self._connect()) as db, db:
            self._save(db, item, action)

    @staticmethod
    def _save(db: sqlite3.Connection, item: Item, action: str) -> None:
        data = item.model_dump_json()
        db.execute("UPDATE items SET data = ? WHERE id = ?", (data, item.id))
        db.execute(
            "INSERT INTO events (item_id, at, action, data) VALUES (?, ?, ?, ?)",
            (item.id, datetime.now(UTC).isoformat(timespec="seconds"), action, data),
        )

    def events(self, item_id: int) -> list[dict]:
        rows = self._read("SELECT * FROM events WHERE item_id = ? ORDER BY id", (item_id,))
        return [{"at": r["at"], "action": r["action"], **json.loads(r["data"])} for r in rows]
