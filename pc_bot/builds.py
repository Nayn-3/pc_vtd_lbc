"""Configurations de PC à monter et revendre : coût des pièces, marge et pièces manquantes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .analyzer import euros
from .catalog import ComponentCatalog
from .inventory import Inventory
from .models import Category, Component
from .pricing import PriceEngine


class BuildError(Exception):
    """Configuration invalide : le message est destiné à l'utilisateur."""


@dataclass(frozen=True)
class Build:
    name: str
    parts: tuple[str, ...]
    sale_price: float | None = None
    # Frais fixes hors pièces surveillées : boîtier, ventirad, pâte thermique, port...
    extras: dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_config(cls, raw: dict[str, Any]) -> Build:
        return cls(str(raw["name"]), tuple(str(p) for p in raw.get("parts") or ()),
                   raw.get("sale_price"),
                   {str(k): float(v) for k, v in (raw.get("extras") or {}).items()})


def load_builds(config: list[dict[str, Any]] | None) -> list[Build]:
    return [Build.from_config(raw) for raw in config or []]


@dataclass
class PartCost:
    query: str
    component: Component
    cost: float
    source: str
    in_stock: bool = False


@dataclass
class BuildPlan:
    build: Build
    parts: list[PartCost]

    @property
    def extras(self) -> float:
        return sum(self.build.extras.values())

    @property
    def total_cost(self) -> float:
        return round(sum(p.cost for p in self.parts) + self.extras, 2)

    @property
    def margin(self) -> float | None:
        if self.build.sale_price is None:
            return None
        return round(self.build.sale_price - self.total_cost, 2)

    @property
    def to_buy(self) -> list[PartCost]:
        return [p for p in self.parts if not p.in_stock]


class BuildPlanner:
    def __init__(self, catalog: ComponentCatalog, prices: PriceEngine,
                 inventory: Inventory | None = None):
        self.catalog = catalog
        self.prices = prices
        self.inventory = inventory

    def component(self, query: str) -> Component:
        classification = self.catalog.classify(query)
        if (len(classification.components) != 1
                or classification.category in (Category.KIT, Category.PC)):
            raise BuildError(f"Pièce « {query} » non reconnue : précise le modèle "
                             "(ex. « rtx 3060 ti », « ddr4 16go 3200 », « alim 650w gold »).")
        return classification.components[0]

    def plan(self, build: Build, owner: str | None = None) -> BuildPlan:
        """Chaque pièce au prix payé si elle est en stock, sinon au prix du marché."""
        stock = self.inventory.in_stock(owner) if (self.inventory and owner) else []
        parts = []
        for query in build.parts:
            component = self.component(query)
            item = next((i for i in stock if i.model_key == component.key), None)
            if item is not None:
                stock.remove(item)
                parts.append(PartCost(query, component, item.buy_price,
                                      f"en stock (n° {item.id})", in_stock=True))
                continue
            reference = self.prices.reference(component)
            parts.append(PartCost(query, component, reference.value, reference.source))
        return BuildPlan(build, parts)

    def describe(self, plan: BuildPlan) -> str:
        build = plan.build
        lines = [f"🖥️ **{build.name}**"]
        for part in plan.parts:
            mark = "📦" if part.in_stock else "🛒"
            lines.append(f"{mark} {part.component.label} — {euros(part.cost)} ({part.source})")
        for label, cost in build.extras.items():
            lines.append(f"➕ {label} — {euros(cost)}")
        lines.append(f"**Coût total : {euros(plan.total_cost)}**")
        if plan.margin is not None:
            assert build.sale_price is not None
            sign = "+" if plan.margin >= 0 else "−"
            ratio = plan.margin / build.sale_price if build.sale_price else 0
            lines.append(f"Revente visée {euros(build.sale_price)} → marge **{sign}"
                         f"{euros(abs(plan.margin))}** ({ratio * 100:.0f} %)")
        to_buy = plan.to_buy
        if to_buy and len(to_buy) < len(plan.parts):
            lines.append("Reste à acheter : " + ", ".join(p.component.label for p in to_buy))
        elif not to_buy:
            lines.append("✅ Toutes les pièces sont en stock.")
        return "\n".join(lines)

    def overview(self, builds: list[Build], owner: str | None = None) -> str:
        if not builds:
            return ("Aucune configuration définie : ajoute une section « builds » dans "
                    "config/config.yaml, ou utilise /pc rentabilite avec une liste de pièces.")
        blocks = []
        for build in builds:
            try:
                blocks.append(self.describe(self.plan(build, owner)))
            except BuildError as exc:
                blocks.append(f"🖥️ **{build.name}** : ❌ {exc}")
        return "\n\n".join(blocks)[:1900]

    def parts_index(self, builds: list[Build]) -> dict[str, list[str]]:
        """Clé de modèle -> noms des configurations qui utilisent cette pièce."""
        index: dict[str, list[str]] = {}
        for build in builds:
            for query in build.parts:
                try:
                    key = self.component(query).key
                except BuildError:
                    continue
                index.setdefault(key, []).append(build.name)
        return index


def parse_parts(text: str) -> tuple[str, ...]:
    """« rtx 3070, ryzen 5 5600 ; b550 » -> pièces séparées par virgules ou points-virgules."""
    parts = tuple(p.strip() for p in text.replace(";", ",").split(",") if p.strip())
    if not parts:
        raise BuildError("Indique les pièces séparées par des virgules.")
    return parts
