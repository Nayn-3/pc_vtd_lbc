"""Évaluation complète d'une annonce : composant, état, prix et motifs d'intérêt."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from .catalog import ComponentCatalog
from .condition import analyze_condition
from .models import Category, ConditionStatus, Evaluation, Listing
from .pricing import PriceEngine
from .text import find_affirmed, normalize

MIN_PRICE = 5
# Vendeur qui publie en peu de temps plusieurs pièces chères sous le marché : signature d'un
# compte piraté (RTX 4070 Ti Super à 400 € et RTX 5070 Ti à 550 € publiées à 9 s d'écart,
# puis paiement par virement exigé, le 09/11/2026).
BURST_HOURS = 24
BURST_MIN_VALUE = 150
BURST_MIN_DISCOUNT = 0.15
# Annonces de plusieurs pièces, valorisées comme la somme des pièces vendues séparément.
MULTI_PART = {Category.KIT, Category.PC}
# Mots désignant une boîte ; associés à un prix très bas, l'annonce ne vend peut-être que
# l'emballage. Sous BOX_ONLY_RATIO : avertissement (une vraie pièce vendue avec sa boîte
# reste possible). Rejet si le titre commence par la boîte (« Caja placa A520M », vue le
# 02/11/2026 à 15 €) ou si le prix tombe sous BOX_REJECT_RATIO.
BOX_WORDS = re.compile(r"\b(boite|boitier d origine|box|scatola|caja|karton|verpackung"
                       r"|ovp|emballage|carton)\b")
BOX_ONLY_RATIO = 0.5
BOX_REJECT_RATIO = 0.3
# Annonces dont la description indique un échange plutôt qu'une vente.
# Paiement ou contact hors de la plateforme : la signature des arnaques (pas de protection
# acheteur). Négations comprises : « pas de virement » ne déclenche rien.
OFF_PLATFORM = re.compile(
    r"\bwhats ?app\b|\btelegram\b|\bwestern union\b|\bmandat cash\b|\bmoneygram\b"
    r"|\bpaypal (?:entre )?(?:amis|proches)\b|\bpaiement (?:par |en )?virement\b"
    r"|\bvirement (?:bancaire )?(?:uniquement|seulement|obligatoire)\b"
    r"|\b(?:uniquement|seulement) (?:par |en )?virement\b|\bhors (?:de la )?plateforme\b"
    r"|\bsans (?:passer par )?(?:le )?paiement securise\b"
)
# « Lire la description » dans le titre : un défaut ou une condition (pièces seules, prix
# par mois…) souvent cachés dans le texte. Avec un gros rabais, c'est presque toujours un piège.
READ_DESCRIPTION = re.compile(r"\blire (?:la |bien la )?desc(?:ription|riptif)?\b|\blire annonce\b")
READ_DESCRIPTION_MAX_DISCOUNT = 0.40

EXCHANGE_ONLY = re.compile(
    r"\b(?:echange uniquement|uniquement (?:en |a l )?echange|pas de vente|troc uniquement"
    r"|j echange\b[^.]{0,80}\bcontre)\b"
)


def euros(value: float) -> str:
    return f"{value:,.0f} €".replace(",", " ")


def percent(value: float) -> str:
    return f"{value * 100:.0f} %"


def box_only(title: str, price: float, reference: float) -> bool:
    """Annonce qui ne vend très probablement que la boîte (titre déjà normalisé)."""
    match = BOX_WORDS.search(title)
    if not match or price >= reference * BOX_ONLY_RATIO:
        return False
    return match.start() == 0 or price < reference * BOX_REJECT_RATIO


def account_age_months(listing: Listing, today: datetime | None = None) -> int | None:
    """Ancienneté du compte vendeur en mois entiers (None si inconnue)."""
    if listing.seller_since is None:
        return None
    today = today or datetime.now(UTC)
    return ((today.year - listing.seller_since.year) * 12
            + today.month - listing.seller_since.month)


class Analyzer:
    def __init__(self, catalog: ComponentCatalog, prices: PriceEngine, pricing: dict[str, Any],
                 include_full_pcs: bool = False):
        self.catalog = catalog
        self.prices = prices
        self.pricing = pricing
        self.include_full_pcs = include_full_pcs
        # Clé de modèle -> configurations de PC (section « builds ») qui utilisent la pièce.
        self.build_parts: dict[str, list[str]] = {}

    def evaluate(self, listing: Listing) -> Evaluation:
        classification = self.catalog.classify(listing.title, self.include_full_pcs,
                                               listing.description)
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
        reference = (self.prices.kit_reference(components) if category in MULTI_PART
                     else self.prices.reference(components[0]))
        evaluation.reference = reference
        evaluation.discount = 1 - listing.price / reference.value
        self._compute_margin(evaluation)

        if listing.price < reference.value * self.pricing["scam_ratio"]:
            evaluation.rejection = "prix anormalement bas (arnaque ou annonce trompeuse probable)"
            evaluation.suspicious = True
            return evaluation
        if category not in MULTI_PART and box_only(normalize(listing.title), listing.price,
                                                   reference.value):
            evaluation.rejection = ("probablement la boîte seule (prix très bas, « boîte » "
                                    "dans le titre)")
            evaluation.suspicious = True
            return evaluation
        # Compte sans aucun avis qui vend nettement sous le marché : signature des arnaques
        # (comptes créés pour l'occasion). Ne s'applique qu'une fois la réputation connue.
        guard = self.pricing.get("scam_guard") or {}
        max_discount = guard.get("new_account_max_discount")
        if (max_discount is not None and listing.seller_reviews == 0
                and evaluation.discount >= max_discount):
            evaluation.rejection = (f"compte sans aucun avis et prix {percent(evaluation.discount)}"
                                    " sous le marché : arnaque probable")
            evaluation.suspicious = True
            return evaluation
        new_months = guard.get("new_account_months")
        age = account_age_months(listing)
        if (max_discount is not None and new_months and age is not None and age < new_months
                and evaluation.discount >= max_discount):
            evaluation.rejection = (f"compte créé il y a moins de {new_months} mois et prix "
                                    f"{percent(evaluation.discount)} sous le marché : arnaque "
                                    "probable")
            evaluation.suspicious = True
            return evaluation
        off_platform = find_affirmed(OFF_PLATFORM, normalize(listing.text))
        if off_platform:
            phrase = off_platform.group(0)
            evaluation.rejection = (f"paiement ou contact hors plateforme (« {phrase} ») : "
                                    "arnaque probable")
            evaluation.suspicious = True
            return evaluation
        if (READ_DESCRIPTION.search(normalize(listing.title))
                and evaluation.discount >= READ_DESCRIPTION_MAX_DISCOUNT):
            evaluation.rejection = ("« lire la description » dans le titre et prix "
                                    f"{percent(evaluation.discount)} sous le marché : défaut ou "
                                    "condition cachée probable")
            evaluation.suspicious = True
            return evaluation
        # Même article, même prix, déjà supprimé par la plateforme sous un autre titre ou
        # compte : arnaque republiée en série (vu sur Vinted, une « RTX 5070 Ti » à 639 €
        # remise en ligne dix fois en deux semaines).
        if category not in MULTI_PART:
            twins = self.prices.storage.removed_twins(listing, components[0].key)
            if twins:
                evaluation.rejection = (f"même article au même prix déjà supprimé {twins} fois "
                                        "par la plateforme : arnaque republiée probable")
                evaluation.suspicious = True
                return evaluation
        evaluation.watchable = (category not in MULTI_PART
                                and condition.status is ConditionStatus.OK)

        if category.value in (self.pricing.get("watch_only_categories") or []):
            evaluation.rejection = "catégorie suivie uniquement via les listes de souhaits"
            return evaluation

        max_price = self.pricing.get("max_price", {}).get(category.value)
        if max_price is not None and listing.price > max_price:
            evaluation.rejection = f"au-dessus du budget ({euros(max_price)})"
            return evaluation
        repairable = condition.status is ConditionStatus.REPAIRABLE
        threshold = self.pricing["repairable_threshold" if repairable else "deal_threshold"]
        if category is Category.PC and not repairable:
            threshold = self.pricing.get("pc_deal_threshold", threshold)
        if evaluation.discount < threshold:
            evaluation.rejection = (f"remise de {percent(evaluation.discount)} insuffisante "
                                    f"(minimum {percent(threshold)})")
            return evaluation

        min_margin = (self.pricing.get("min_net_margin_by_category") or {}).get(
            category.value, self.pricing.get("min_net_margin", self.pricing.get("min_savings", 0)))
        if (evaluation.net_margin or 0) < min_margin:
            evaluation.rejection = (f"marge nette de {euros(evaluation.net_margin or 0)} trop "
                                    f"faible après frais et port (minimum {euros(min_margin)})")
            return evaluation

        evaluation.is_deal = True
        self._explain(evaluation)
        return evaluation

    def _compute_margin(self, evaluation: Evaluation) -> None:
        """Coût réel (frais acheteur + port) et marge nette estimée à la revente."""
        listing, reference = evaluation.listing, evaluation.reference
        category = evaluation.classification.category
        assert reference is not None and category is not None
        costs = self.pricing.get("costs", {})
        fees = costs.get("buyer_fees", {}).get(listing.source, {})
        if listing.buyer_total and listing.buyer_total >= listing.price:
            price_with_fees = listing.buyer_total
        else:
            price_with_fees = (listing.price * (1 + fees.get("percent", 0))
                               + fees.get("fixed", 0))
        shipping = listing.shipping_price
        if shipping is None:
            shipping = costs.get("shipping", {}).get(category.value, 0)
        evaluation.purchase_cost = round(price_with_fees + shipping, 2)
        # Revendre vite demande de s'aligner un peu sous les prix demandés (négociation),
        # sauf si la référence vient déjà de prix de vente constatés.
        discount = 0 if reference.from_sales else costs.get("resale_discount", 0)
        evaluation.resale_value = round(reference.value * (1 - discount), 2)
        evaluation.net_margin = round(evaluation.resale_value - evaluation.purchase_cost, 2)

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
        if evaluation.purchase_cost is not None:
            alert.reasons.append(f"Coût réel estimé : {euros(evaluation.purchase_cost)} "
                                 "(frais de la plateforme et port compris).")
        self._explain_details(alert)
        return alert

    def _explain(self, evaluation: Evaluation) -> None:
        reference = evaluation.reference
        assert reference is not None and evaluation.discount is not None
        reasons = evaluation.reasons
        reasons.append(f"Prix {percent(evaluation.discount)} sous la référence de "
                       f"{euros(reference.value)} ({reference.source}).")
        listing = evaluation.listing
        assert evaluation.purchase_cost is not None and evaluation.net_margin is not None
        reasons.append(f"Coût réel : {euros(evaluation.purchase_cost)} ({euros(listing.price)} "
                       f"+ {euros(evaluation.purchase_cost - listing.price)} de frais et port).")
        reasons.append(f"Marge nette estimée : ~{euros(evaluation.net_margin)} en revendant "
                       f"~{euros(evaluation.resale_value or 0)}.")
        self._explain_details(evaluation)

    def _explain_details(self, evaluation: Evaluation) -> None:
        """Motifs et points de vigilance communs à toutes les alertes."""
        listing = evaluation.listing
        reference = evaluation.reference
        assert reference is not None
        reasons, warnings = evaluation.reasons, evaluation.warnings
        condition = evaluation.condition
        components = evaluation.classification.components
        category = evaluation.classification.category
        if category is Category.KIT:
            reasons.append(f"Kit de {len(components)} pièces : "
                           + ", ".join(f"{c.label} (~{euros(c.ref_price)})" for c in components)
                           + ".")
        if category is Category.PC:
            known = [c for c in components if not c.key.startswith("estimation:")]
            estimated = [c for c in components if c.key.startswith("estimation:")]
            reasons.append("Valeur en pièces détachées : "
                           + ", ".join(f"{c.label} (~{euros(c.ref_price)})" for c in known)
                           + (" + " + ", ".join(f"{c.label} ~{euros(c.ref_price)}"
                                                for c in estimated) if estimated else "") + ".")
            if estimated:
                warnings.append("Pièces non détaillées estimées au prix d'entrée de gamme : "
                                "vérifie la configuration exacte avec le vendeur.")
        for component in components:
            reasons.extend(component.notes)
        if category not in MULTI_PART:
            builds = self.build_parts.get(components[0].key)
            if builds:
                reasons.append("🧩 Utile pour ta config " + ", ".join(f"« {b} »" for b in builds)
                               + ".")
            speed = self.prices.sell_speed(components[0].key)
            if speed:
                reasons.append(f"Se revend en ~{speed.days:.0f} jour(s) d'après {speed.sales} "
                               "annonces parties récemment.")
        if condition:
            reasons.extend(condition.positives)
            reasons.extend(f"Défaut réparable : {issue}" for issue in condition.issues)
            warnings.extend(condition.warnings)
        if listing.seller_is_pro:
            reasons.append("Vendeur professionnel : garantie légale de conformité.")
        if listing.seller_reviews:
            stars = f"{listing.seller_rating * 5:.1f}/5 ".replace(".", ",") \
                if listing.seller_rating is not None else ""
            line = f"Vendeur : {stars}({listing.seller_reviews} avis)."
            if listing.seller_rating is not None and listing.seller_reviews >= 3 \
                    and listing.seller_rating < 0.8:
                warnings.append(f"Note du vendeur faible : {line}")
            else:
                reasons.append(line)
        elif listing.seller_reviews == 0:
            warnings.append("Compte vendeur sans aucun avis : demande des photos datées avec "
                            "ton pseudo et paie uniquement via la plateforme.")
        burst = self.seller_burst(listing) if reference.value >= BURST_MIN_VALUE else []
        if burst:
            warnings.insert(0, "⚠️ VENDEUR SUSPECT : il a aussi publié "
                            + ", ".join(f"{title[:40]} à {euros(price)}" for title, price in burst)
                            + f" sous le prix du marché en moins de {BURST_HOURS} h. Schéma "
                            "typique d'un compte piraté : refuse tout paiement hors plateforme "
                            "(virement, lien de paiement envoyé par message).")

        if reference.samples < self.prices.min_samples:
            warnings.append(f"Référence estimée : seulement {reference.samples} annonce(s) "
                            "comparable(s) observée(s) pour l'instant.")
        if (evaluation.classification.category not in MULTI_PART
                and listing.price < reference.value * BOX_ONLY_RATIO
                and BOX_WORDS.search(normalize(listing.title))):
            warnings.insert(0, "⚠️ POSSIBLEMENT LA BOÎTE SEULE : prix très bas et « boîte » dans "
                               "le titre. Vérifie les photos et demande au vendeur avant "
                               "d'acheter.")
        if listing.price < reference.value * 0.4:
            warnings.append("Prix très bas : vérifie le profil du vendeur et paie uniquement "
                            "via la plateforme.")
        if not listing.description_checked:
            warnings.append("Description non vérifiée : lis-la avant d'acheter.")

    def seller_burst(self, listing: Listing) -> list[tuple[str, float]]:
        """Autres pièces chères publiées sous le marché par le même vendeur, récemment."""
        if not listing.seller:
            return []
        since = datetime.now(UTC) - timedelta(hours=BURST_HOURS)
        suspicious = []
        for title, price in self.prices.storage.recent_from_seller(
                listing.source, listing.seller, since, listing.uid):
            classification = self.catalog.classify(title, self.include_full_pcs)
            if classification.category is None or classification.category in MULTI_PART:
                continue
            value = self.prices.reference(classification.components[0]).value
            if value >= BURST_MIN_VALUE and price <= value * (1 - BURST_MIN_DISCOUNT):
                suspicious.append((title, price))
        return suspicious

    def record(self, evaluation: Evaluation) -> None:
        """Mémorise le prix d'une annonce fonctionnelle d'un composant unique."""
        classification = evaluation.classification
        if (classification.category is None or classification.category in MULTI_PART
                or evaluation.suspicious or evaluation.condition is None
                or evaluation.condition.status is not ConditionStatus.OK):
            return
        self.prices.record(evaluation.listing.uid, classification.components[0],
                           evaluation.listing.price)
