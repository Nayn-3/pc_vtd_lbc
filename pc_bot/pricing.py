"""Calcul du prix de référence d'un composant à partir de l'historique observé."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .catalog import ComponentCatalog
from .condition import analyze_condition
from .models import Category, Component, ConditionStatus, Listing, PriceReference
from .storage import Storage

# Les prix hors de cette plage autour de la valeur catalogue ne sont pas mémorisés
# (boîtes vides, arnaques, prix "à débattre" fantaisistes).
MIN_RATIO, MAX_RATIO = 0.3, 2.5
# Médiane robuste : une fois assez de prix, ceux trop loin de la médiane sont écartés
# (arnaques sous le marché, prix fantaisistes au-dessus) avant de la recalculer.
TRIM_LOW, TRIM_HIGH, TRIM_MIN_SAMPLES = 0.55, 2.0, 5


def robust_median(values: list[float]) -> tuple[float, int]:
    """(médiane, nombre de prix retenus) après retrait des valeurs aberrantes."""
    median = statistics.median(values)
    if len(values) < TRIM_MIN_SAMPLES:
        return median, len(values)
    kept = [v for v in values if TRIM_LOW * median <= v <= TRIM_HIGH * median]
    return statistics.median(kept), len(kept)


def stale_observations(storage: Storage, catalog: ComponentCatalog
                       ) -> list[tuple[str, str, float, str, str, str | None]]:
    """Prix mémorisés que les règles actuelles classent autrement.

    Renvoie (uid, modèle, prix, titre, raison, nouveau modèle ou None pour supprimer). Sert
    à nettoyer l'historique après une correction de la reconnaissance des annonces.
    """
    stale = []
    for uid, key, price, title in storage.observations_with_titles():
        classification = catalog.classify(title)
        components = classification.components
        if classification.category in (None, Category.KIT, Category.PC):
            reason = classification.rejection or "kit"
        elif not MIN_RATIO <= price / components[0].ref_price <= MAX_RATIO:
            reason = "prix aberrant"
        elif analyze_condition(Listing("", "", title, price, "")).status is not ConditionStatus.OK:
            reason = "défaut signalé dans le titre"
        elif components[0].key != key:
            stale.append((uid, key, price, title, "modèle corrigé", components[0].key))
            continue
        else:
            continue
        stale.append((uid, key, price, title, reason, None))
    return stale


@dataclass
class SellSpeed:
    days: float
    sales: int


# Fenêtre courte utilisée en priorité quand elle contient assez de données : le marché peut
# bouger vite (+40 % sur les cartes graphiques en six mois en 2026) et une médiane sur 30 jours
# retarde alors sur le prix réel. Nombre minimum d'annonces / de ventes pour s'y fier.
RECENT_MIN_SAMPLES, RECENT_MIN_SALES = 8, 5


class PriceEngine:
    def __init__(self, storage: Storage, history_days: int = 30, min_samples: int = 5,
                 min_sales: int = 3, recent_days: int | None = 14):
        self.storage = storage
        self.history_days = history_days
        self.min_samples = min_samples
        # Ventes constatées nécessaires avant d'utiliser leur prix comme référence.
        self.min_sales = min_sales
        self.recent_days = recent_days if recent_days and recent_days < history_days else None

    def _since(self, days: int | None = None) -> datetime:
        return datetime.now(UTC) - timedelta(days=days or self.history_days)

    def reference(self, component: Component) -> PriceReference:
        """Prix de référence, du plus fiable au moins fiable : ventes constatées récentes, puis
        sur toute la fenêtre, puis annonces récentes, puis sur toute la fenêtre, puis le
        catalogue. Les ventes passent avant les prix demandés, souvent optimistes."""
        windows = [(self.history_days, self.min_samples, self.min_sales)]
        if self.recent_days:
            windows.insert(0, (self.recent_days, max(self.min_samples, RECENT_MIN_SAMPLES),
                               max(self.min_sales, RECENT_MIN_SALES)))
        data = [(days, min_samples, min_sales, *self._history(component.key, days, min_samples))
                for days, min_samples, min_sales in windows]
        for days, _, min_sales, sales, _ in data:
            if len(sales) >= min_sales:
                value, count = robust_median(sales)
                return PriceReference(round(value, 2),
                                      f"médiane de {count} ventes constatées sur {days} j",
                                      count, from_sales=True)
        for days, min_samples, _, _, prices in data:
            if len(prices) >= min_samples:
                value, count = robust_median(prices)
                return PriceReference(round(value, 2),
                                      f"médiane de {count} annonces sur {days} j", count)
        return PriceReference(component.ref_price, "estimation du catalogue", len(data[-1][4]))

    def _history(self, model_key: str, days: int, min_samples: int
                 ) -> tuple[list[float], list[float]]:
        """(prix des ventes crédibles, prix demandés) sur ``days`` jours."""
        since = self._since(days)
        sales = [s.price for s in self.storage.sales_since(model_key, since)]
        prices = self.storage.prices_since(model_key, since)
        if len(prices) >= min_samples:
            # Une « vente » très sous les prix demandés est rarement une vraie vente au prix
            # du marché (arnaque marquée vendue, pièce défectueuse décrite plus loin).
            floor = TRIM_LOW * statistics.median(prices)
            sales = [price for price in sales if price >= floor]
        return sales, prices

    def sell_speed(self, model_key: str) -> SellSpeed | None:
        """Délai médian entre la publication et la disparition des annonces du modèle."""
        sales = self.storage.sales_since(model_key, self._since())
        if len(sales) < self.min_sales:
            return None
        return SellSpeed(round(statistics.median(s.days_on_market for s in sales), 1), len(sales))

    def kit_reference(self, components: list[Component]) -> PriceReference:
        refs = [self.reference(c) for c in components]
        from_history = sum(1 for r in refs if r.samples >= self.min_samples)
        source = "somme des pièces vendues séparément"
        if from_history:
            source += f" ({from_history}/{len(refs)} d'après l'historique)"
        return PriceReference(round(sum(r.value for r in refs), 2), source,
                              min(r.samples for r in refs))

    def record(self, uid: str, component: Component, price: float) -> bool:
        if not MIN_RATIO * component.ref_price <= price <= MAX_RATIO * component.ref_price:
            return False
        self.storage.record_price(uid, component.key, price)
        return True
