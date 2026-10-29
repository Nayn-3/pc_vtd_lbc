"""Persistance SQLite : annonces déjà vues et historique des prix observés."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .models import Listing

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    uid TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    price REAL NOT NULL,
    url TEXT NOT NULL,
    category TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    notified_price REAL
);
CREATE TABLE IF NOT EXISTS price_observations (
    uid TEXT NOT NULL,
    model_key TEXT NOT NULL,
    price REAL NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY (uid, model_key)
);
CREATE INDEX IF NOT EXISTS idx_observations_model
    ON price_observations (model_key, observed_at);
"""


@dataclass
class StoredListing:
    uid: str
    price: float
    notified_price: float | None


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Storage:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=10)
        # WAL : le bot Discord lit la base pendant que la boucle de recherche écrit.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def get_listing(self, uid: str) -> StoredListing | None:
        row = self.conn.execute(
            "SELECT uid, price, notified_price FROM listings WHERE uid = ?", (uid,)
        ).fetchone()
        return StoredListing(*row) if row else None

    def save_listing(self, listing: Listing, category: str | None) -> None:
        now = _now()
        with self.conn:
            self.conn.execute(
                """INSERT INTO listings (uid, source, title, price, url, category, first_seen,
                                         last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(uid) DO UPDATE SET
                       title = excluded.title, price = excluded.price,
                       category = excluded.category, last_seen = excluded.last_seen""",
                (listing.uid, listing.source, listing.title, listing.price, listing.url,
                 category, now, now),
            )

    def mark_notified(self, uid: str, price: float) -> None:
        with self.conn:
            self.conn.execute("UPDATE listings SET notified_price = ? WHERE uid = ?", (price, uid))

    def record_price(self, uid: str, model_key: str, price: float,
                     observed_at: datetime | None = None) -> None:
        when = (observed_at or datetime.now(UTC)).isoformat()
        with self.conn:
            self.conn.execute(
                """INSERT INTO price_observations (uid, model_key, price, observed_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(uid, model_key) DO UPDATE SET
                       price = excluded.price, observed_at = excluded.observed_at""",
                (uid, model_key, price, when),
            )

    def prices_since(self, model_key: str, since: datetime) -> list[float]:
        rows = self.conn.execute(
            "SELECT price FROM price_observations WHERE model_key = ? AND observed_at >= ?",
            (model_key, since.isoformat()),
        )
        return [row[0] for row in rows]

    def observations_with_titles(self) -> list[tuple[str, str, float, str]]:
        """(uid, modèle, prix, titre) de chaque prix mémorisé dont l'annonce est connue."""
        rows = self.conn.execute(
            "SELECT o.uid, o.model_key, o.price, l.title FROM price_observations o"
            " JOIN listings l ON l.uid = o.uid ORDER BY o.model_key"
        )
        return list(rows)

    def rekey_observation(self, uid: str, old_key: str, new_key: str) -> None:
        """Rattache un prix mémorisé à un autre modèle en gardant sa date."""
        with self.conn:
            self.conn.execute(
                "UPDATE OR IGNORE price_observations SET model_key = ?"
                " WHERE uid = ? AND model_key = ?",
                (new_key, uid, old_key),
            )
            self.conn.execute(
                "DELETE FROM price_observations WHERE uid = ? AND model_key = ?", (uid, old_key)
            )

    def delete_observation(self, uid: str, model_key: str) -> None:
        with self.conn:
            self.conn.execute(
                "DELETE FROM price_observations WHERE uid = ? AND model_key = ?", (uid, model_key)
            )

    def models_since(self, since: datetime) -> dict[str, list[float]]:
        rows = self.conn.execute(
            "SELECT model_key, price FROM price_observations WHERE observed_at >= ?"
            " ORDER BY model_key",
            (since.isoformat(),),
        )
        result: dict[str, list[float]] = {}
        for key, price in rows:
            result.setdefault(key, []).append(price)
        return result
