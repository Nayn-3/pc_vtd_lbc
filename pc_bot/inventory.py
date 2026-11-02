"""Suivi des achats et des reventes : stock, marge réelle et bilan, par membre Discord."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .analyzer import euros
from .catalog import ComponentCatalog
from .models import Category
from .pricing import PriceEngine

SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL,
    uid TEXT,
    title TEXT NOT NULL,
    category TEXT,
    model_key TEXT,
    buy_price REAL NOT NULL,
    bought_at TEXT NOT NULL,
    sale_price REAL,
    sold_at TEXT
);
CREATE TABLE IF NOT EXISTS feedback (
    uid TEXT NOT NULL,
    owner TEXT NOT NULL,
    verdict TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (uid, owner)
);
"""


class InventoryError(Exception):
    """Commande refusée : le message est destiné à l'utilisateur."""


@dataclass
class Item:
    id: int
    title: str
    category: str | None
    model_key: str | None
    buy_price: float
    bought_at: datetime
    sale_price: float | None = None
    sold_at: datetime | None = None

    @property
    def profit(self) -> float | None:
        return None if self.sale_price is None else self.sale_price - self.buy_price


def _date(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class Inventory:
    """Stock enregistré dans la base du bot (une connexion par thread)."""

    COLUMNS = "id, title, category, model_key, buy_price, bought_at, sale_price, sold_at"

    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=10)
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def _items(self, where: str, params: tuple) -> list[Item]:
        rows = self.conn.execute(f"SELECT {self.COLUMNS} FROM inventory WHERE {where}"
                                 " ORDER BY bought_at", params)
        return [Item(r[0], r[1], r[2], r[3], r[4], _date(r[5]), r[6], _date(r[7])) for r in rows]

    def add(self, owner: str, title: str, buy_price: float, *, uid: str | None = None,
            category: str | None = None, model_key: str | None = None) -> int:
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO inventory (owner, uid, title, category, model_key, buy_price,"
                " bought_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (owner, uid, title, category, model_key, buy_price,
                 datetime.now(UTC).isoformat()))
        return int(cursor.lastrowid)

    def in_stock(self, owner: str) -> list[Item]:
        return self._items("owner = ? AND sold_at IS NULL", (owner,))

    def sold_since(self, owner: str, since: datetime) -> list[Item]:
        return self._items("owner = ? AND sold_at >= ?", (owner, since.isoformat()))

    def bought_since(self, owner: str, since: datetime) -> list[Item]:
        return self._items("owner = ? AND bought_at >= ?", (owner, since.isoformat()))

    def get(self, owner: str, item_id: int) -> Item | None:
        items = self._items("owner = ? AND id = ?", (owner, item_id))
        return items[0] if items else None

    def has_uid(self, owner: str, uid: str) -> bool:
        return self.conn.execute("SELECT 1 FROM inventory WHERE owner = ? AND uid = ?",
                                 (owner, uid)).fetchone() is not None

    def sell(self, owner: str, item_id: int, price: float) -> None:
        with self.conn:
            self.conn.execute("UPDATE inventory SET sale_price = ?, sold_at = ? WHERE owner = ?"
                              " AND id = ?",
                              (price, datetime.now(UTC).isoformat(), owner, item_id))

    def remove(self, owner: str, item_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM inventory WHERE owner = ? AND id = ?",
                              (owner, item_id))

    def record_feedback(self, uid: str, owner: str, verdict: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO feedback (uid, owner, verdict, created_at)"
                " VALUES (?, ?, ?, ?)", (uid, owner, verdict, datetime.now(UTC).isoformat()))


class InventoryService:
    """Logique des boutons « Acheté » / « Pas intéressé » et des commandes /stock."""

    def __init__(self, inventory: Inventory, catalog: ComponentCatalog, prices: PriceEngine):
        self.inventory = inventory
        self.catalog = catalog
        self.prices = prices

    def _identify(self, title: str) -> tuple[str | None, str | None]:
        """(catégorie, clé du modèle) reconnus dans un titre."""
        classification = self.catalog.classify(title, include_full_pcs=True)
        category = classification.category
        key = None
        if category is not None and category not in (Category.KIT, Category.PC):
            key = classification.components[0].key
        return (category.value if category else None), key

    def listing_title_and_price(self, uid: str) -> tuple[str, float] | None:
        storage = self.prices.storage
        known = storage.listing_seller(uid)
        stored = storage.get_listing(uid)
        if known is None or stored is None:
            return None
        return known[2], stored.price

    def add_from_listing(self, owner: str, uid: str, price: float) -> str:
        if price <= 0:
            raise InventoryError("Le prix payé doit être positif.")
        known = self.listing_title_and_price(uid)
        if known is None:
            raise InventoryError("Annonce inconnue du bot : ajoute-la avec /stock ajouter.")
        if self.inventory.has_uid(owner, uid):
            raise InventoryError("Cette annonce est déjà dans ton stock.")
        title = known[0]
        category, key = self._identify(title)
        item_id = self.inventory.add(owner, title, price, uid=uid, category=category,
                                     model_key=key)
        return f"✅ Ajouté à ton stock (n° {item_id}) : {title[:80]} — {euros(price)}."

    def add_manual(self, owner: str, title: str, price: float) -> str:
        if price <= 0:
            raise InventoryError("Le prix payé doit être positif.")
        category, key = self._identify(title)
        item_id = self.inventory.add(owner, title, price, category=category, model_key=key)
        return f"✅ Ajouté à ton stock (n° {item_id}) : {title[:80]} — {euros(price)}."

    def _current_value(self, item: Item) -> float | None:
        if not item.model_key:
            return None
        classification = self.catalog.classify(item.title, include_full_pcs=True)
        if not classification.components:
            return None
        return self.prices.reference(classification.components[0]).value

    def describe_stock(self, owner: str) -> str:
        items = self.inventory.in_stock(owner)
        if not items:
            return ("Ton stock est vide. Clique sur « ✅ Acheté » sous une alerte, ou utilise "
                    "/stock ajouter.")
        now = datetime.now(UTC)
        lines = ["**Ton stock** — n° · article · prix payé · valeur actuelle"]
        invested = value = 0.0
        for item in items:
            days = (now - item.bought_at).days
            current = self._current_value(item)
            invested += item.buy_price
            value += current or item.buy_price
            line = f"• **{item.id}** · {item.title[:50]} · {euros(item.buy_price)} ({days} j)"
            if current:
                line += f" · ~{euros(current)}"
            lines.append(line)
        lines.append(f"\nInvesti : **{euros(invested)}** · valeur estimée : **{euros(value)}**")
        return "\n".join(lines)[:1900]

    def sell(self, owner: str, item_id: int, price: float) -> str:
        item = self.inventory.get(owner, item_id)
        if item is None or item.sold_at is not None:
            raise InventoryError(f"L'article n° {item_id} n'est pas dans ton stock.")
        self.inventory.sell(owner, item_id, price)
        profit = price - item.buy_price
        days = (datetime.now(UTC) - item.bought_at).days
        sign = "+" if profit >= 0 else "−"
        return (f"💰 Vendu : {item.title[:60]} — acheté {euros(item.buy_price)}, revendu "
                f"{euros(price)}, marge **{sign}{euros(abs(profit))}** en {days} jour(s).")

    def remove(self, owner: str, item_id: int) -> str:
        item = self.inventory.get(owner, item_id)
        if item is None:
            raise InventoryError(f"L'article n° {item_id} n'existe pas.")
        self.inventory.remove(owner, item_id)
        return f"🗑️ Article n° {item_id} retiré : {item.title[:60]}."

    def report(self, owner: str, days: int = 30) -> str:
        since = datetime.now(UTC) - timedelta(days=days)
        sold = self.inventory.sold_since(owner, since)
        bought = self.inventory.bought_since(owner, since)
        stock = self.inventory.in_stock(owner)
        revenue = sum(i.sale_price or 0 for i in sold)
        profit = sum(i.profit or 0 for i in sold)
        lines = [
            f"📈 **Bilan sur {days} jours**",
            f"• Achats : {len(bought)} article(s) pour {euros(sum(i.buy_price for i in bought))}",
            f"• Ventes : {len(sold)} article(s) pour {euros(revenue)}",
            f"• Marge réalisée : **{'+' if profit >= 0 else '−'}{euros(abs(profit))}**",
            f"• En stock : {len(stock)} article(s), {euros(sum(i.buy_price for i in stock))} "
            "immobilisés",
        ]
        if sold:
            best = max(sold, key=lambda i: i.profit or 0)
            avg_days = sum((i.sold_at - i.bought_at).days for i in sold if i.sold_at) / len(sold)
            lines.append(f"• Meilleure vente : {best.title[:50]} (+{euros(best.profit or 0)})")
            lines.append(f"• Délai moyen de revente : {avg_days:.0f} jour(s)")
        return "\n".join(lines)
