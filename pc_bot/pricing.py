"""Calcul du prix de référence d'un composant à partir de l'historique observé."""

from __future__ import annotations

import statistics
from datetime import UTC, datetime, timedelta

from .models import Component, PriceReference
from .storage import Storage

# Les prix hors de cette plage autour de la valeur catalogue ne sont pas mémorisés
# (boîtes vides, arnaques, prix "à débattre" fantaisistes).
MIN_RATIO, MAX_RATIO = 0.3, 2.5


class PriceEngine:
    def __init__(self, storage: Storage, history_days: int = 30, min_samples: int = 5):
        self.storage = storage
        self.history_days = history_days
        self.min_samples = min_samples

    def _since(self) -> datetime:
        return datetime.now(UTC) - timedelta(days=self.history_days)

    def reference(self, component: Component) -> PriceReference:
        prices = self.storage.prices_since(component.key, self._since())
        if len(prices) >= self.min_samples:
            return PriceReference(
                round(statistics.median(prices), 2),
                f"médiane de {len(prices)} annonces sur {self.history_days} j",
                len(prices),
            )
        return PriceReference(component.ref_price, "estimation du catalogue", len(prices))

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
