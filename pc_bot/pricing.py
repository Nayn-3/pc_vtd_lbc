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


class PriceEngine:
    def __init__(self, storage: Storage, history_days: int = 30, min_samples: int = 5,
                 min_sales: int = 3):
        self.storage = storage
        self.history_days = history_days
        self.min_samples = min_samples
        # Ventes constatées nécessaires avant d'utiliser leur prix comme référence.
        self.min_sales = min_sales

    def _since(self) -> datetime:
        return datetime.now(UTC) - timedelta(days=self.history_days)

    def reference(self, component: Component) -> PriceReference:
        sales = self.storage.sales_since(component.key, self._since())
        if len(sales) >= self.min_sales:
            return PriceReference(
                round(statistics.median(s.price for s in sales), 2),
                f"médiane de {len(sales)} ventes constatées sur {self.history_days} j",
                len(sales), from_sales=True,
            )
        prices = self.storage.prices_since(component.key, self._since())
        if len(prices) >= self.min_samples:
            return PriceReference(
                round(statistics.median(prices), 2),
                f"médiane de {len(prices)} annonces sur {self.history_days} j",
                len(prices),
            )
        return PriceReference(component.ref_price, "estimation du catalogue", len(prices))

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
