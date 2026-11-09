"""Listes de souhaits par utilisateur : stockage SQLite et logique des commandes Discord."""

from __future__ import annotations

import re
import sqlite3
import statistics
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .analyzer import Analyzer, euros
from .catalog import ComponentCatalog
from .config import Search
from .models import Category, Evaluation, Listing
from .pricing import PriceEngine
from .text import is_distinctive_title

# Propriétaire des souhaits déclarés dans config/config.yaml (alertes par webhook).
CONFIG_OWNER = "config"

SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    owner TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    query TEXT NOT NULL,
    model_key TEXT NOT NULL,
    max_price REAL NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner, model_key)
);
CREATE TABLE IF NOT EXISTS watch_notifications (
    uid TEXT NOT NULL,
    owner TEXT NOT NULL,
    price REAL NOT NULL,
    notified_at TEXT NOT NULL,
    PRIMARY KEY (uid, owner)
);
"""


@dataclass(frozen=True)
class Watch:
    owner: str
    owner_name: str
    query: str
    model_key: str
    max_price: float


class WatchError(Exception):
    """Commande refusée : le message est destiné à l'utilisateur."""


class WatchStore:
    """Souhaits enregistrés via Discord. Chaque thread ouvre sa propre instance."""

    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=10)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def add(self, watch: Watch) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO watches (owner, owner_name, query, model_key, max_price, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(owner, model_key) DO UPDATE SET
                       owner_name = excluded.owner_name, query = excluded.query,
                       max_price = excluded.max_price""",
                (watch.owner, watch.owner_name, watch.query, watch.model_key, watch.max_price,
                 datetime.now(UTC).isoformat()),
            )

    def remove(self, owner: str, model_key: str) -> bool:
        with self.conn:
            cursor = self.conn.execute(
                "DELETE FROM watches WHERE owner = ? AND model_key = ?", (owner, model_key)
            )
        return cursor.rowcount > 0

    def _select(self, where: str = "", params: tuple = ()) -> list[Watch]:
        rows = self.conn.execute(
            "SELECT owner, owner_name, query, model_key, max_price FROM watches "
            f"{where} ORDER BY created_at", params
        )
        return [Watch(*row) for row in rows]

    def all(self) -> list[Watch]:
        return self._select()

    def for_owner(self, owner: str) -> list[Watch]:
        return self._select("WHERE owner = ?", (owner,))

    def last_notified_price(self, uid: str, owner: str) -> float | None:
        row = self.conn.execute(
            "SELECT price FROM watch_notifications WHERE uid = ? AND owner = ?", (uid, owner)
        ).fetchone()
        return row[0] if row else None

    def mark_notified(self, uid: str, owner: str, price: float) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO watch_notifications (uid, owner, price, notified_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(uid, owner) DO UPDATE SET
                       price = excluded.price, notified_at = excluded.notified_at""",
                (uid, owner, price, datetime.now(UTC).isoformat()),
            )


MEMORY_VARIANT = re.compile(r" \d+gb$")


def watch_matches(watch_key: str, key: str) -> bool:
    """Un souhait sans quantité de mémoire (« raspberry pi 5 », « rtx 3060 ») couvre toutes
    les versions (« raspberry pi 5 8gb », « rtx 3060 12gb »), mais pas « rtx 3060 ti »."""
    return key == watch_key or (key.startswith(watch_key)
                                and MEMORY_VARIANT.fullmatch(key[len(watch_key):]) is not None)


def watch_searches(watches: list[Watch]) -> list[Search]:
    """Une recherche prioritaire par modèle surveillé, au prix maximum le plus haut demandé."""
    by_model: dict[str, Search] = {}
    for watch in watches:
        current = by_model.get(watch.model_key)
        if current is None or watch.max_price > (current.max_price or 0):
            query = current.query if current else watch.query
            by_model[watch.model_key] = Search(query, watch.max_price, priority=True)
    return list(by_model.values())


def build_test_alert(analyzer: Analyzer, watch: Watch | None,
                     default_model: str = "rtx 5070 ti") -> Evaluation:
    """Fausse alerte « [TEST] » pour vérifier la réception des messages privés."""
    query = watch.query if watch else default_model
    component = analyzer.catalog.classify(query).components[0]
    max_price = watch.max_price if watch else component.ref_price
    # Prix crédible (ni arnaque ni hors budget) pour que la fiche soit complète.
    price = round(max(min(max_price, component.ref_price) * 0.95, component.ref_price * 0.5))
    listing = Listing("vinted", "test", f"[TEST] {component.label}", price,
                      "https://www.vinted.fr", "Annonce de test : testé et fonctionnel, facture "
                      "disponible.", published_at=datetime.now(UTC))
    alert = analyzer.for_watch(analyzer.evaluate(listing), max_price)
    alert.warnings.insert(0, "Ceci est un message de test : cette annonce n'existe pas.")
    return alert


LISTING_ID = {
    "vinted": re.compile(r"vinted\.[a-z.]+/items/(\d+)"),
    "leboncoin": re.compile(r"leboncoin\.fr/.*?(\d{6,})"),
}


def listing_uid_from_url(url: str) -> str | None:
    for source, pattern in LISTING_ID.items():
        match = pattern.search(url)
        if match:
            return f"{source}:{match.group(1)}"
    return None


class WatchService:
    """Logique des commandes /souhait et /prix, indépendante de Discord."""

    def __init__(self, store: WatchStore, catalog: ComponentCatalog, prices: PriceEngine, *,
                 max_per_user: int = 3, max_models: int = 8):
        self.store = store
        self.catalog = catalog
        self.prices = prices
        self.max_per_user = max_per_user
        self.max_models = max_models

    def resolve(self, model: str):
        classification = self.catalog.classify(model)
        if len(classification.components) != 1 or classification.category in (
                Category.KIT, Category.PC):
            raise WatchError(
                f"Je ne reconnais pas « {model} » comme un modèle précis. Exemples : "
                "« rtx 5070 ti », « ryzen 7 7800x3d », « b650 », « ddr5 32go », "
                "« raspberry pi 5 8go »."
            )
        return classification.components[0]

    def add(self, owner: str, owner_name: str, model: str, max_price: float) -> str:
        if max_price <= 0:
            raise WatchError("Le prix maximum doit être positif.")
        component = self.resolve(model)
        mine = {w.model_key for w in self.store.for_owner(owner)}
        if component.key not in mine and len(mine) >= self.max_per_user:
            raise WatchError(f"Tu as déjà {self.max_per_user} souhaits : retires-en un avec "
                             "/souhait retirer avant d'en ajouter.")
        models = {w.model_key for w in self.store.all()}
        if component.key not in models and len(models) >= self.max_models:
            raise WatchError(f"Le bot surveille déjà {self.max_models} modèles différents "
                             "(limite pour ne pas être bloqué par les sites). Réessaie plus tard.")
        self.store.add(Watch(owner, owner_name, model.strip(), component.key, max_price))
        reference = self.prices.reference(component)
        return (f"⭐ **{component.label}** ajouté à ta liste, jusqu'à **{euros(max_price)}**.\n"
                f"Prix de référence actuel : {euros(reference.value)} ({reference.source}).\n"
                "Tu recevras un message privé dès qu'une annonce correspond.")

    def remove(self, owner: str, model: str) -> str:
        component = self.resolve(model)
        if not self.store.remove(owner, component.key):
            raise WatchError(f"**{component.label}** n'est pas dans ta liste.")
        return f"**{component.label}** retiré de ta liste."

    def describe(self, owner: str) -> str:
        watches = self.store.for_owner(owner)
        if not watches:
            return "Ta liste est vide. Ajoute un modèle avec /souhait ajouter."
        lines = [f"• **{w.query}** jusqu'à {euros(w.max_price)}" for w in watches]
        return "Ta liste de souhaits :\n" + "\n".join(lines)

    def market_overview(self, category: str | None = None, limit: int = 15,
                        history_days: int = 30) -> str:
        """Modèles les plus vus avec leurs prix (équivalent de « python -m pc_bot prices »)."""
        since = datetime.now(UTC) - timedelta(days=history_days)
        models = self.prices.storage.models_since(since)
        if category:
            models = {k: v for k, v in models.items() if k.startswith(category + ":")}
        if not models:
            return "Pas encore de prix observés" + (" pour cette catégorie." if category else ".")
        ranked = sorted(models.items(), key=lambda item: -len(item[1]))[:limit]
        lines = [f"**Modèles les plus vus ({history_days} j)** — annonces · médiane · minimum"]
        for key, prices in ranked:
            line = (f"• **{key.split(':', 1)[1]}** — {len(prices)} · "
                    f"{euros(statistics.median(prices))} · {euros(min(prices))}")
            sales = self.prices.storage.sales_since(key, since)
            if sales:
                line += (f" · {len(sales)} parties à "
                         f"{euros(statistics.median(s.price for s in sales))} en "
                         f"~{statistics.median(s.days_on_market for s in sales):.0f} j")
            lines.append(line)
        text = "\n".join(lines)
        # Limite de 2 000 caractères d'un message Discord.
        while len(text) > 1900 and len(lines) > 2:
            lines.pop()
            text = "\n".join(lines) + "\n…"
        return text

    def ignore_from_url(self, url: str) -> str:
        """Commande /ignorer : blackliste le vendeur d'une annonce et purge ses prix."""
        uid = listing_uid_from_url(url)
        if uid is None:
            raise WatchError("Lien non reconnu : colle le lien complet d'une annonce Vinted ou "
                             "Leboncoin.")
        storage = self.prices.storage
        known = storage.listing_seller(uid)
        if known is None:
            raise WatchError("Je n'ai jamais vu cette annonce : je ne peux pas identifier son "
                             "vendeur.")
        source, seller, title = known
        if is_distinctive_title(title):
            # Le titre est bloqué aussi : l'arnaqueur republie souvent depuis un nouveau compte.
            storage.ignore_title(source, title)
            removed = storage.purge_title(source, title)
            message = f"🚫 Annonce « {title[:60]} » ignorée, y compris ses republications"
        else:
            # Titre banal (« Carte graphique RTX 4070 Ti super ») : le bloquer écarterait aussi
            # les vendeurs honnêtes qui écrivent le même. Seuls l'annonce et le vendeur le sont.
            removed = storage.purge_uid(uid)
            message = (f"🚫 Annonce « {title[:60]} » ignorée (titre trop banal pour bloquer "
                       "ses republications)")
        if seller:
            removed += storage.ignore_seller(source, seller, f"signalé via {uid}")
            message += f", et vendeur **{seller}** bloqué"
        return message + f". {removed} prix retiré(s) de l'historique."

    def price_info(self, model: str, history_days: int = 30) -> str:
        component = self.resolve(model)
        reference = self.prices.reference(component)
        since = datetime.now(UTC) - timedelta(days=history_days)
        prices = self.store_prices(component.key, since)
        text = f"**{component.label}** : référence {euros(reference.value)} ({reference.source})."
        if prices:
            text += (f"\n{len(prices)} annonces vues sur {history_days} j : médiane "
                     f"{euros(statistics.median(prices))}, de {euros(min(prices))} à "
                     f"{euros(max(prices))}.")
        sales = self.prices.storage.sales_since(component.key, since)
        if sales:
            text += (f"\n{len(sales)} annonces parties (vendues) : médiane "
                     f"{euros(statistics.median(s.price for s in sales))}, en "
                     f"~{statistics.median(s.days_on_market for s in sales):.0f} jour(s).")
        return text

    def store_prices(self, model_key: str, since: datetime) -> list[float]:
        return self.prices.storage.prices_since(model_key, since)
