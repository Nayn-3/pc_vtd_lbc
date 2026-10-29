"""Évaluation complète d'une annonce : composant, état, prix et motifs d'intérêt."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from .catalog import ComponentCatalog
from .condition import analyze_condition
from .models import Category, ConditionStatus, Evaluation, Listing
from .pricing import PriceEngine
from .text import normalize

MIN_PRICE = 5
# Mots désignant une boîte ; associés à un prix très bas, l'annonce ne vend que l'emballage.
BOX_WORDS = re.compile(r"\b(boite|boitier d origine|box|scatola|caja|karton|verpackung"
                       r"|ovp|emballage|carton)\b")
BOX_ONLY_RATIO = 0.5
# Annonces dont la description indique un échange plutôt qu'une vente.
EXCHANGE_ONLY = re.compile(
    r"\b(?:echange uniquement|uniquement (?:en |a l )?echange|pas de vente|troc uniquement"
    r"|j echange\b[^.]{0,80}\bcontre)\b"
)


def euros(value: float) -> str:
    return f"{value:,.0f} €".replace(",", " ")


def percent(value: float) -> str:
    return f"{value * 100:.0f} %"


class Analyzer:
    def __init__(self, catalog: ComponentCatalog, prices: PriceEngine, pricing: dict[str, Any],
                 include_full_pcs: bool = False):
        self.catalog = catalog
        self.prices = prices
        self.pricing = pricing
        self.include_full_pcs = include_full_pcs

    def evaluate(self, listing: Listing) -> Evaluation:
        classification = self.catalog.classify(listing.title, self.include_full_pcs)
        evaluation = Evaluation(listing, classification)
        category = classification.category
        if category is None:
            evaluation.rejection = classification.rejection
            return evaluation
        if listing.unavailable:
            evaluation.rejection = "annonce retirée ou indisponible"
            return evaluation
        if listing.price < MIN_PRICE:
            evaluation.rejection = "prix symbolique"
            return evaluation

        if EXCHANGE_ONLY.search(normalize(listing.description)):
            evaluation.rejection = "échange proposé, pas une vente"
            return evaluation

        condition = analyze_condition(listing)
        evaluation.condition = condition
        if condition.status is ConditionStatus.DEFECTIVE:
            evaluation.rejection = "défectueux : " + ", ".join(condition.issues)
            return evaluation

        components = classification.components
        reference = (self.prices.kit_reference(components) if category is Category.KIT
                     else self.prices.reference(components[0]))
        evaluation.reference = reference
        evaluation.discount = 1 - listing.price / reference.value

        if listing.price < reference.value * self.pricing["scam_ratio"]:
            evaluation.rejection = "prix anormalement bas (arnaque ou annonce trompeuse probable)"
            return evaluation
        if (category is Category.GPU and listing.price < reference.value * BOX_ONLY_RATIO
                and BOX_WORDS.search(normalize(listing.title))):
            evaluation.rejection = "prix très bas et « boîte » dans le titre : probablement " \
                                   "la boîte seule ou une arnaque"
            return evaluation
        evaluation.watchable = (category is not Category.KIT
                                and condition.status is ConditionStatus.OK)

        max_price = self.pricing.get("max_price", {}).get(category.value)
        if max_price is not None and listing.price > max_price:
            evaluation.rejection = f"au-dessus du budget ({euros(max_price)})"
            return evaluation
        repairable = condition.status is ConditionStatus.REPAIRABLE
        threshold = self.pricing["repairable_threshold" if repairable else "deal_threshold"]
        if evaluation.discount < threshold:
            evaluation.rejection = (f"remise de {percent(evaluation.discount)} insuffisante "
                                    f"(minimum {percent(threshold)})")
            return evaluation

        min_savings = self.pricing.get("min_savings", 0)
        if (evaluation.savings or 0) < min_savings:
            evaluation.rejection = (f"économie de {euros(evaluation.savings or 0)} trop faible "
                                    f"(minimum {euros(min_savings)})")
            return evaluation

        evaluation.is_deal = True
        self._explain(evaluation)
        return evaluation

    def for_watch(self, evaluation: Evaluation, max_price: float) -> Evaluation:
        """Fiche d'alerte pour une liste de souhaits (achat perso sous ``max_price``)."""
        assert evaluation.watchable and evaluation.reference is not None
        alert = replace(evaluation, watch=True, is_deal=True, rejection=None, reasons=[],
                        warnings=[], outcome=None)
        discount = evaluation.discount or 0
        alert.reasons.append(f"⭐ Sur ta liste de souhaits : {euros(evaluation.listing.price)}"
                             f" pour un budget de {euros(max_price)}.")
        position = "sous" if discount >= 0 else "au-dessus de"
        alert.reasons.append(f"{percent(abs(discount))} {position} la référence de "
                             f"{euros(evaluation.reference.value)} "
                             f"({evaluation.reference.source}).")
        self._explain_details(alert)
        return alert

    def _explain(self, evaluation: Evaluation) -> None:
        reference = evaluation.reference
        assert reference is not None and evaluation.discount is not None
        reasons = evaluation.reasons
        reasons.append(f"Prix {percent(evaluation.discount)} sous la référence de "
                       f"{euros(reference.value)} ({reference.source}).")
        reasons.append(f"Marge brute potentielle à la revente : environ "
                       f"{euros(evaluation.savings or 0)}.")
        self._explain_details(evaluation)

    def _explain_details(self, evaluation: Evaluation) -> None:
        """Motifs et points de vigilance communs à toutes les alertes."""
        listing = evaluation.listing
        reference = evaluation.reference
        assert reference is not None
        reasons, warnings = evaluation.reasons, evaluation.warnings
        condition = evaluation.condition
        components = evaluation.classification.components
        if evaluation.classification.category is Category.KIT:
            reasons.append(f"Kit de {len(components)} pièces : "
                           + ", ".join(f"{c.label} (~{euros(c.ref_price)})" for c in components)
                           + ".")
        for component in components:
            reasons.extend(component.notes)
        if condition:
            reasons.extend(condition.positives)
            reasons.extend(f"Défaut réparable : {issue}" for issue in condition.issues)
            warnings.extend(condition.warnings)
        if listing.seller_is_pro:
            reasons.append("Vendeur professionnel : garantie légale de conformité.")

        if reference.samples < self.prices.min_samples:
            warnings.append(f"Référence estimée : seulement {reference.samples} annonce(s) "
                            "comparable(s) observée(s) pour l'instant.")
        if listing.price < reference.value * 0.4:
            warnings.append("Prix très bas : vérifie le profil du vendeur et paie uniquement "
                            "via la plateforme.")
        if not listing.description_checked:
            warnings.append("Description non vérifiée : lis-la avant d'acheter.")

    def record(self, evaluation: Evaluation) -> None:
        """Mémorise le prix d'une annonce fonctionnelle d'un composant unique."""
        classification = evaluation.classification
        if (classification.category in (None, Category.KIT)
                or evaluation.condition is None
                or evaluation.condition.status is not ConditionStatus.OK):
            return
        self.prices.record(evaluation.listing.uid, classification.components[0],
                           evaluation.listing.price)
