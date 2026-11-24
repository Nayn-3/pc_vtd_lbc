"""Structures de données partagées par tout le projet."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum


class Category(StrEnum):
    GPU = "gpu"
    CPU = "cpu"
    MOTHERBOARD = "motherboard"
    RAM = "ram"
    SSD = "ssd"
    PSU = "psu"
    COOLING = "cooling"
    CASE = "case"
    KIT = "kit"
    PC = "pc"
    # Mini-ordinateurs (Raspberry Pi) : suivis via les listes de souhaits uniquement.
    SBC = "sbc"

    @property
    def label(self) -> str:
        return CATEGORY_LABELS[self]


CATEGORY_LABELS = {
    Category.GPU: "Carte graphique",
    Category.CPU: "Processeur",
    Category.MOTHERBOARD: "Carte mère",
    Category.RAM: "Mémoire vive",
    Category.SSD: "SSD",
    Category.PSU: "Alimentation",
    Category.COOLING: "Refroidissement",
    Category.CASE: "Boîtier",
    Category.KIT: "Kit / lot",
    Category.PC: "PC complet",
    Category.SBC: "Raspberry Pi",
}


@dataclass
class Listing:
    """Une annonce telle que récupérée sur une plateforme."""

    source: str
    id: str
    title: str
    price: float
    url: str
    description: str = ""
    image_url: str | None = None
    location: str | None = None
    published_at: datetime | None = None
    shipping_price: float | None = None
    buyer_total: float | None = None
    condition: str | None = None
    seller: str | None = None
    seller_is_pro: bool = False
    # Réputation du vendeur : nombre d'avis et note de 0 à 1 (None si inconnue).
    seller_reviews: int | None = None
    seller_rating: float | None = None
    # Date de création du compte vendeur (« Membre depuis juillet 2022 » sur Leboncoin).
    seller_since: date | None = None
    description_checked: bool = True
    # Réputation du vendeur à lire sur la page de l'annonce (Leboncoin) avant de l'alerter.
    seller_checked: bool = True
    # Annonce retirée, vendue ou masquée (constaté en ouvrant sa page).
    unavailable: bool = False

    @property
    def uid(self) -> str:
        return f"{self.source}:{self.id}"

    @property
    def text(self) -> str:
        return f"{self.title}\n{self.description}"

    def age_hours(self, now: datetime | None = None) -> float | None:
        if self.published_at is None:
            return None
        now = now or datetime.now(UTC)
        return (now - self.published_at).total_seconds() / 3600


@dataclass(frozen=True)
class Component:
    """Un composant reconnu dans une annonce, avec sa valeur de référence catalogue."""

    category: Category
    key: str
    label: str
    ref_price: float
    platform: str | None = None
    notes: tuple[str, ...] = ()


@dataclass
class Classification:
    category: Category | None
    components: list[Component] = field(default_factory=list)
    rejection: str | None = None

    @property
    def label(self) -> str:
        return " + ".join(c.label for c in self.components)


class ConditionStatus(StrEnum):
    OK = "ok"
    REPAIRABLE = "repairable"
    DEFECTIVE = "defective"


@dataclass
class ConditionReport:
    status: ConditionStatus
    issues: list[str] = field(default_factory=list)
    positives: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return {
            ConditionStatus.OK: "Fonctionnel",
            ConditionStatus.REPAIRABLE: "Défaut réparable",
            ConditionStatus.DEFECTIVE: "Défectueux",
        }[self.status]


@dataclass
class PriceReference:
    value: float
    source: str
    samples: int = 0
    # Calculée sur des prix de vente constatés (annonces vendues) plutôt que demandés.
    from_sales: bool = False


@dataclass
class Evaluation:
    listing: Listing
    classification: Classification
    condition: ConditionReport | None = None
    reference: PriceReference | None = None
    discount: float | None = None
    # Coût réel d'achat (prix + frais de la plateforme + port) et marge nette à la revente.
    purchase_cost: float | None = None
    resale_value: float | None = None
    net_margin: float | None = None
    is_deal: bool = False
    rejection: str | None = None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Composant seul, fonctionnel et sans signe d'arnaque : éligible aux listes de souhaits.
    watchable: bool = False
    # Arnaque probable (prix trop bas, compte neuf, série republiée…) : prix non mémorisé.
    suspicious: bool = False
    # Fiche destinée à une liste de souhaits (copie de l'évaluation, motifs dédiés).
    watch: bool = False
    # Nombre d'alertes envoyées aux listes de souhaits pour cette annonce.
    watch_alerts: int = 0
    # Suite donnée à une bonne affaire : "envoyée", "trop ancienne" ou "échec d'envoi".
    outcome: str | None = None

    @property
    def savings(self) -> float | None:
        if self.reference is None:
            return None
        return self.reference.value - self.listing.price
