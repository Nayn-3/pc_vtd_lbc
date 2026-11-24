"""Persistance SQLite : annonces déjà vues et historique des prix observés."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .models import Listing
from .text import is_distinctive_title, normalize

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
-- Compteurs du résumé quotidien, par période de résumé (conservés aux redémarrages).
CREATE TABLE IF NOT EXISTS report_counters (
    period TEXT NOT NULL,
    name TEXT NOT NULL,
    value INTEGER NOT NULL,
    PRIMARY KEY (period, name)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
-- Titres d'annonces ignorés (/ignore) : bloque les republications depuis de nouveaux comptes.
CREATE TABLE IF NOT EXISTS ignored_titles (
    source TEXT NOT NULL,
    title_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source, title_key)
);
-- Vendeurs ignorés (arnaques signalées avec /ignore).
CREATE TABLE IF NOT EXISTS ignored_sellers (
    source TEXT NOT NULL,
    seller TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source, seller)
);
"""

# Colonnes ajoutées après la première version : créées au démarrage si elles manquent.
LISTING_COLUMNS = {
    "published_at": "TEXT",
    # Suivi des annonces parties : dernière vérification, date et nature de la disparition.
    "last_checked": "TEXT",
    "gone_at": "TEXT",
    "gone_status": "TEXT",
    "notified_at": "TEXT",
    # Repérage des republications : vendeur et titre normalisé.
    "seller": "TEXT",
    "title_key": "TEXT",
    # Modèle reconnu (gpu:rtx 3070…), même quand son prix n'est pas mémorisé : sert à
    # repérer les arnaques republiées en série sous des titres différents.
    "model_key": "TEXT",
}

# Sites où une disparition « gone » (sans vente constatée) signifie une annonce supprimée,
# souvent par la modération : Vinted distingue « vendu » et « supprimé ». Sur Leboncoin,
# toute annonce partie est « gone » (vente comprise), la règle ne s'y applique donc pas.
SALE_AWARE_SOURCES = ("vinted",)
# Annonce supprimée moins de N jours après sa première apparition : arnaque probable.
FAST_REMOVAL_DAYS = 7


@dataclass
class Sale:
    """Annonce d'un modèle suivi qui a disparu (vendue ou retirée)."""

    price: float
    days_on_market: float


@dataclass
class StoredListing:
    uid: str
    price: float
    notified_price: float | None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _already_counted(seen: set[tuple[str, str, str]], source: str, title: str | None,
                     seller: str | None) -> bool:
    """Vrai si une annonce au même titre particulier, ou du même vendeur, a déjà été comptée
    (republication) ; sinon la mémorise et renvoie faux."""
    keys = []
    if title and is_distinctive_title(title):
        keys.append((source, "title", normalize(title)))
    if seller:
        keys.append((source, "seller", seller))
    if any(key in seen for key in keys):
        return True
    seen.update(keys)
    return False


def _fast_removal(source: str, first_seen: str | None, gone_at: str | None,
                  gone_status: str | None) -> bool:
    """Annonce supprimée (pas vendue) peu après sa publication, sur un site qui distingue
    les deux : arnaque retirée par la modération, son prix ne reflète pas le marché."""
    if source not in SALE_AWARE_SOURCES or gone_status != "gone" or not (first_seen
                                                                           and gone_at):
        return False
    life = datetime.fromisoformat(gone_at) - datetime.fromisoformat(first_seen)
    return life <= timedelta(days=FAST_REMOVAL_DAYS)


class Storage:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=10)
        # WAL : le bot Discord lit la base pendant que la boucle de recherche écrit.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        existing = {row[1] for row in self.conn.execute("PRAGMA table_info(listings)")}
        with self.conn:
            for column, kind in LISTING_COLUMNS.items():
                if column not in existing:
                    self.conn.execute(f"ALTER TABLE listings ADD COLUMN {column} {kind}")
            # Annonces enregistrées avant l'ajout du titre normalisé (repérage des doublons).
            rows = self.conn.execute(
                "SELECT uid, title FROM listings WHERE title_key IS NULL").fetchall()
            self.conn.executemany("UPDATE listings SET title_key = ? WHERE uid = ?",
                                  [(normalize(title), uid) for uid, title in rows])
            # Modèle des annonces enregistrées avant l'ajout de la colonne.
            self.conn.execute(
                """UPDATE listings SET model_key = (SELECT o.model_key FROM price_observations o
                                                    WHERE o.uid = listings.uid LIMIT 1)
                   WHERE model_key IS NULL""")

    def close(self) -> None:
        self.conn.close()

    def get_listing(self, uid: str) -> StoredListing | None:
        row = self.conn.execute(
            "SELECT uid, price, notified_price FROM listings WHERE uid = ?", (uid,)
        ).fetchone()
        return StoredListing(*row) if row else None

    def save_listing(self, listing: Listing, category: str | None,
                     model_key: str | None = None) -> None:
        now = _now()
        with self.conn:
            self.conn.execute(
                """INSERT INTO listings (uid, source, title, price, url, category, first_seen,
                                         last_seen, published_at, seller, title_key,
                                         model_key)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(uid) DO UPDATE SET
                       title = excluded.title, price = excluded.price,
                       category = excluded.category, last_seen = excluded.last_seen,
                       published_at = COALESCE(listings.published_at, excluded.published_at),
                       seller = COALESCE(excluded.seller, listings.seller),
                       title_key = excluded.title_key,
                       model_key = COALESCE(excluded.model_key, listings.model_key)""",
                (listing.uid, listing.source, listing.title, listing.price, listing.url,
                 category, now, now,
                 listing.published_at.isoformat() if listing.published_at else None,
                 listing.seller, normalize(listing.title), model_key),
            )

    def mark_notified(self, uid: str, price: float) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE listings SET notified_price = ?, notified_at = ? WHERE uid = ?",
                (price, _now(), uid))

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
        """Prix demandés pour un modèle, nettoyés des doublons et des arnaques repérées.

        - une annonce Vinted supprimée vite sans être vendue (arnaque retirée par la
          modération) ne compte pas ;
        - une même annonce republiée (même titre particulier, ou même vendeur) ne compte
          qu'une fois, à son prix le plus récent.
        """
        rows = self.conn.execute(
            """SELECT o.price, l.source, l.title, l.seller, l.first_seen, l.gone_at,
                      l.gone_status
               FROM price_observations o LEFT JOIN listings l ON l.uid = o.uid
               WHERE o.model_key = ? AND o.observed_at >= ?
               ORDER BY o.observed_at DESC""",
            (model_key, since.isoformat()),
        )
        prices: list[float] = []
        seen: set[tuple[str, str, str]] = set()
        for price, source, title, seller, first_seen, gone_at, gone_status in rows:
            if source is None:  # prix sans annonce connue (anciennes données, tests)
                prices.append(price)
                continue
            if _fast_removal(source, first_seen, gone_at, gone_status):
                continue
            if _already_counted(seen, source, title, seller):
                continue
            prices.append(price)
        return prices

    def removed_twins(self, listing: Listing, model_key: str, days: int = 14,
                      tolerance: float = 0.01) -> int:
        """Annonces du même modèle, au même prix, supprimées vite sans être vendues.

        Signature des arnaques en série : la même fausse annonce est republiée depuis de
        nouveaux comptes, avec un titre un peu différent, à chaque suppression.
        """
        if listing.source not in SALE_AWARE_SOURCES:
            return 0
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        row = self.conn.execute(
            """SELECT COUNT(*) FROM listings
               WHERE source = ? AND uid != ? AND model_key = ? AND first_seen >= ?
                 AND ABS(price - ?) <= ? * ? AND gone_status = 'gone'
                 AND julianday(gone_at) - julianday(first_seen) <= ?""",
            (listing.source, listing.uid, model_key, since, listing.price, tolerance,
             listing.price, FAST_REMOVAL_DAYS),
        ).fetchone()
        return row[0]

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

    # -- Suivi des annonces parties -----------------------------------------------------

    def listings_to_check(self, source: str, limit: int, min_age_hours: float = 12,
                          recheck_hours: float = 24, max_age_days: int = 30
                          ) -> list[tuple[str, str]]:
        """(uid, url) d'annonces de modèles suivis à revérifier, les moins récemment vues."""
        now = datetime.now(UTC)
        rows = self.conn.execute(
            """SELECT l.uid, l.url FROM listings l
               WHERE l.source = ? AND l.gone_at IS NULL
                 AND EXISTS (SELECT 1 FROM price_observations o WHERE o.uid = l.uid)
                 AND l.first_seen <= ? AND l.first_seen >= ?
                 AND (l.last_checked IS NULL OR l.last_checked <= ?)
               ORDER BY l.last_checked IS NOT NULL, l.last_checked, l.first_seen
               LIMIT ?""",
            (source, (now - timedelta(hours=min_age_hours)).isoformat(),
             (now - timedelta(days=max_age_days)).isoformat(),
             (now - timedelta(hours=recheck_hours)).isoformat(), limit),
        )
        return list(rows)

    def mark_checked(self, uid: str, status: str) -> None:
        """status : "active", ou "sold" / "gone" pour une annonce vendue ou disparue."""
        now = _now()
        with self.conn:
            if status == "active":
                self.conn.execute("UPDATE listings SET last_checked = ? WHERE uid = ?",
                                  (now, uid))
            else:
                self.conn.execute(
                    "UPDATE listings SET last_checked = ?, gone_at = ?, gone_status = ?"
                    " WHERE uid = ?", (now, now, status, uid))

    # -- Republications et vendeurs ignorés ------------------------------------------

    # Un titre identique au caractère près et assez particulier (au moins deux mots propres à
    # l'annonce, voir text.is_distinctive_title) ne vient pas de deux vendeurs par hasard :
    # c'est la même annonce, même depuis un nouveau compte.

    def find_repost(self, listing: Listing, within_hours: float = 48,
                    price_tolerance: float = 0.05) -> str | None:
        """Annonce déjà vue que celle-ci republie : même site, même titre et prix proche, vue
        dans les ``within_hours`` dernières heures. Pour un titre court et banal (« RTX
        3070 »), le vendeur doit aussi être le même."""
        since = (datetime.now(UTC) - timedelta(hours=within_hours)).isoformat()
        title_key = normalize(listing.title)
        distinctive = is_distinctive_title(listing.title)
        row = self.conn.execute(
            """SELECT uid FROM listings
               WHERE source = ? AND uid != ? AND title_key = ? AND last_seen >= ?
                 AND ABS(price - ?) <= ? * ?
                 AND (? OR ? IS NULL OR seller IS NULL OR seller = ?)
               ORDER BY first_seen LIMIT 1""",
            (listing.source, listing.uid, title_key, since, listing.price,
             price_tolerance, listing.price, distinctive, listing.seller, listing.seller),
        ).fetchone()
        return row[0] if row else None

    def ignore_title(self, source: str, title: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO ignored_titles (source, title_key, created_at)"
                " VALUES (?, ?, ?)", (source, normalize(title), _now()))

    def is_ignored_title(self, source: str, title: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM ignored_titles WHERE source = ? AND title_key = ?",
            (source, normalize(title)),
        ).fetchone() is not None

    def ignore_seller(self, source: str, seller: str, reason: str = "") -> int:
        """Ignore un vendeur et retire ses prix de l'historique ; renvoie le nombre retiré."""
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO ignored_sellers (source, seller, reason, created_at)"
                " VALUES (?, ?, ?, ?)", (source, seller, reason, _now()))
            cursor = self.conn.execute(
                """DELETE FROM price_observations WHERE uid IN
                   (SELECT uid FROM listings WHERE source = ? AND seller = ?)""",
                (source, seller))
        return cursor.rowcount

    def is_ignored(self, source: str, seller: str | None) -> bool:
        if not seller:
            return False
        return self.conn.execute(
            "SELECT 1 FROM ignored_sellers WHERE source = ? AND seller = ?", (source, seller)
        ).fetchone() is not None

    def listing_seller(self, uid: str) -> tuple[str, str | None, str] | None:
        """(source, vendeur, titre) d'une annonce connue."""
        row = self.conn.execute(
            "SELECT source, seller, title FROM listings WHERE uid = ?", (uid,)).fetchone()
        return tuple(row) if row else None

    def recent_from_seller(self, source: str, seller: str, since: datetime,
                           exclude_uid: str) -> list[tuple[str, float]]:
        """(titre, prix) des autres annonces publiées par ce vendeur depuis ``since``."""
        return [tuple(row) for row in self.conn.execute(
            """SELECT title, price FROM listings
               WHERE source = ? AND seller = ? AND uid != ? AND first_seen >= ?
               ORDER BY first_seen""",
            (source, seller, exclude_uid, since.astimezone(UTC).isoformat()))]

    def unignore_title(self, source: str, title: str) -> bool:
        with self.conn:
            cursor = self.conn.execute(
                "DELETE FROM ignored_titles WHERE source = ? AND title_key = ?",
                (source, normalize(title)))
        return cursor.rowcount > 0

    def purge_uid(self, uid: str) -> int:
        """Retire de l'historique le prix d'une seule annonce."""
        with self.conn:
            cursor = self.conn.execute("DELETE FROM price_observations WHERE uid = ?", (uid,))
        return cursor.rowcount

    def purge_title(self, source: str, title: str) -> int:
        """Retire de l'historique les prix de toutes les annonces portant ce titre."""
        with self.conn:
            cursor = self.conn.execute(
                """DELETE FROM price_observations WHERE uid IN
                   (SELECT uid FROM listings WHERE source = ? AND title_key = ?)""",
                (source, normalize(title)))
        return cursor.rowcount

    # Seules les ventes confirmées comptent : une annonce supprimée (souvent une arnaque
    # retirée par la plateforme) n'est pas une vente.

    def sales_since(self, model_key: str, since: datetime) -> list[Sale]:
        """Ventes constatées. Une même annonce remise en vente (même titre particulier ou
        même vendeur) ne compte qu'une fois : une arnaque « vendue », annulée puis republiée
        ne doit pas tirer la médiane vers son prix d'appât."""
        rows = self.conn.execute(
            """SELECT l.price, COALESCE(l.published_at, l.first_seen), l.gone_at, l.source,
                      l.title, l.seller
               FROM price_observations o JOIN listings l ON l.uid = o.uid
               WHERE o.model_key = ? AND l.gone_at >= ? AND l.gone_status = 'sold'
               ORDER BY l.gone_at DESC""",
            (model_key, since.isoformat()),
        )
        sales = []
        seen: set[tuple[str, str, str]] = set()
        for price, start, end, source, title, seller in rows:
            if _already_counted(seen, source, title, seller):
                continue
            days = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
            sales.append(Sale(price, max(0.0, days / 86400)))
        return sales

    def sales_by_model(self, since: datetime) -> dict[str, list[Sale]]:
        rows = self.conn.execute(
            """SELECT o.model_key, l.price, COALESCE(l.published_at, l.first_seen), l.gone_at
               FROM price_observations o JOIN listings l ON l.uid = o.uid
               WHERE l.gone_at >= ? AND l.gone_status = 'sold'""", (since.isoformat(),))
        result: dict[str, list[Sale]] = {}
        for key, price, start, end in rows:
            days = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
            result.setdefault(key, []).append(Sale(price, max(0.0, days / 86400)))
        return result

    def notified_since(self, since: datetime) -> list[tuple[str, str, float, str]]:
        """(source, titre, prix, url) des affaires envoyées depuis ``since``."""
        rows = self.conn.execute(
            "SELECT source, title, notified_price, url FROM listings WHERE notified_at >= ?"
            " ORDER BY notified_at", (since.isoformat(),))
        return list(rows)

    # -- Résumé quotidien ---------------------------------------------------------------

    def add_counters(self, period: str, increments: dict[str, int]) -> None:
        with self.conn:
            for name, value in increments.items():
                if value:
                    self.conn.execute(
                        """INSERT INTO report_counters (period, name, value) VALUES (?, ?, ?)
                           ON CONFLICT(period, name) DO UPDATE SET value = value + ?""",
                        (period, name, value, value))

    def counters(self, period: str) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT name, value FROM report_counters WHERE period = ?", (period,))
        return dict(rows)

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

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
