"""Analyse de l'état annoncé : défauts rédhibitoires, défauts réparables, points positifs."""

from __future__ import annotations

import re

from .models import ConditionReport, ConditionStatus, Listing
from .text import find_affirmed, normalize, normalize_sentences

# Défauts rédhibitoires : jamais intéressants, même à très bas prix.
FATAL = [
    (r"\bsans (?:le )?pcb\b|\bpcb (?:seul|manquant|absent)\b|\bpas de pcb\b", "PCB manquant"),
    (r"\b(?:gpu|puce|die|chip) (?:manquante?|absente?|retiree?|arrachee?)\b"
     r"|\bsans (?:gpu|puce|die)\b", "puce manquante"),
    (r"\bartefacts?\b|\bartifacts?\b", "artefacts à l'écran (GPU ou VRAM défaillant)"),
    (r"\b(?:memoire|vram|gddr\w*|ram) (?:defaillante|defectueuse|hs|morte|endommagee)\b"
     r"|\berreurs? (?:memoire|vram)\b", "mémoire défaillante"),
    (r"\b(?:grillee?s?|brulee?s?|cramee?s?|fondue?s?|court circuit|oxyd\w*|corrosion"
     r"|tombee? (?:a|dans) l eau|noyee?)\b", "composant brûlé, fondu ou oxydé"),
    (r"\bcode 43\b", "erreur code 43 (souvent matérielle)"),
    (r"\breball\w*\b", "nécessite un reballing"),
    (r"\bfissur\w*\b|\bpcb (?:tordu|plie|casse)\w*\b", "PCB ou puce fissuré"),
    (r"\b(?:crash\w*|plante\w*|ecran bleu|bsod|instable\w*)\b", "instabilité / plantages"),
]

# Défauts réparables facilement : (motif, défaut, piste de réparation).
REPAIRABLE = [
    (r"\b(?:pins?|broches?|pattes?) (?:tordu\w*|plie\w*|courbe\w*)\b"
     r"|\btordu\w* (?:pins?|broches?)\b",
     "pins tordus", "redressables avec une carte bancaire ou une aiguille et de la patience"),
    (r"\b(?:ventilateurs?|ventilos?|fans?) (?:hs|casse\w*|bruyant\w*|qui (?:frotte|claque)\w*"
     r"|ne tourne\w* (?:pas|plus)|defectueu\w*|a changer|mort\w*)\b",
     "ventilateur défectueux", "ventilateurs de remplacement à 10-20 € (AliExpress, Amazon)"),
    (r"\b(?:pate thermique|pads? thermiques?) (?:a (?:changer|refaire)|seche\w*)\b"
     r"|\bsurchauffe\w*\b",
     "pâte ou pads thermiques à refaire", "repaste et pads neufs pour environ 15 €"),
    (r"\bbios (?:a (?:re)?flasher|corrompu\w*|a mettre a jour|pas a jour)\b",
     "BIOS à flasher", "BIOS Flashback ou programmateur CH341A à environ 10 €"),
    (r"\b(?:loquet|clip|languette|attache)s? (?:casse\w*|manquant\w*)\b",
     "loquet ou clip cassé", "réparation mécanique simple"),
]

# Défauts esthétiques : signalés mais n'empêchent pas l'affaire.
COSMETIC = [
    (r"\b(?:rgb|leds?|eclairage)s? (?:hs|ne fonctionne\w* (?:pas|plus)|defectueu\w*|mort\w*)\b",
     "éclairage RGB défectueux (esthétique)"),
    (r"\b(?:rayure|rayee?|eraflure|trace)s?\b", "traces ou rayures esthétiques"),
    (r"\bcables? (?:manquant\w*|non fourni\w*)\b|\bsans (?:les )?cables?\b", "câbles non fournis"),
]

# Symptômes génériques : défectueux sauf si une cause réparable est identifiée.
SYMPTOMS = re.compile(
    r"\bhs\b|\ben panne\b|\bpanne\b|\bdefectueu\w*|\bdefaillant\w*|\bne fonctionne (?:pas|plus)\b"
    r"|\bnon fonctionnel\w*|\ba reparer\b|\bpour pieces?\b|\bne s allume (?:pas|plus)\b"
    r"|\bne demarre (?:pas|plus)\b|\bne (?:boot|post)e? (?:pas|plus)\b|\becran noir\b"
    r"|\b(?:pas|aucun) d(?:e |\s)?(?:affichage|image)\b|\bno display\b|\bmorte?\b|\bprobleme\w*"
    r"|\bcass(?:e|ee)\b"
)

RISKS = [
    (r"\bnon testee?s?\b|\bpas testee?s?\b|\bvendue? en l etat\b"
     r"|\bsans garantie de fonctionnement\b",
     "Non testé / vendu en l'état : risque à intégrer dans le prix."),
    (r"\bminage\b|\bmining\b", "Utilisée pour le minage : vérifier ventilateurs et pads."),
    (r"\boverclock\w*", "Overclocké par le vendeur."),
]

POSITIVES = [
    (r"\bcomme neu(?:f|ve)\b", "État comme neuf"),
    (r"\bneu(?:f|ve)\b|\bjamais (?:utilisee?|servie?|montee?)\b|\bsous blister\b|\bscellee?\b",
     "Annoncé neuf ou jamais utilisé"),
    (r"\bsous garantie\b|\bgarantie (?:jusqu|valable|restante|encore|de \d|\d)",
     "Encore sous garantie"),
    (r"\bfactures?\b", "Facture disponible"),
    (r"\bboite d origine\b|\bavec (?:sa |la )?boite\b|\ben boite\b|\bboite et accessoires\b",
     "Boîte d'origine"),
    (r"\btestee?s? (?:et )?fonctionnel\w*|\bfonctionne parfaitement\b|\b100 ?% fonctionnel\w*"
     r"|\bparfait etat de fonctionnement\b", "Testé et fonctionnel"),
    (r"\bjamais overclock\w*|\bpas d overclock\w*|\baucun overclock\w*", "Jamais overclocké"),
    (r"\bpas de minage\b|\bjamais minee?\b|\baucun minage\b|\bjamais (?:servi|utilisee?) "
     r"(?:pour|au) (?:le )?minage\b", "Pas utilisé pour le minage"),
]

VINTED_POSITIVE = {"neuf avec etiquette", "neuf sans etiquette", "tres bon etat"}
VINTED_RISKY = {"satisfaisant"}


def _compile(rules):
    return [(re.compile(rule[0]), *rule[1:]) for rule in rules]


_FATAL = _compile(FATAL)
_REPAIRABLE = _compile(REPAIRABLE)
_COSMETIC = _compile(COSMETIC)
_RISKS = _compile(RISKS)
_POSITIVES = _compile(POSITIVES)


def _mask(text: str, pattern: re.Pattern[str]) -> str:
    return pattern.sub(lambda m: " " * len(m.group(0)), text)


def analyze_condition(listing: Listing) -> ConditionReport:
    # Une négation ne vaut que dans sa phrase : « Vendue sans boîte. Artefacts à l'écran. »
    text, starts = normalize_sentences(listing.text)

    fatal = [label for pattern, label in _FATAL if find_affirmed(pattern, text, starts)]
    if fatal:
        return ConditionReport(ConditionStatus.DEFECTIVE, issues=fatal)

    issues: list[str] = []
    warnings: list[str] = []
    masked = text
    for pattern, label, fix in _REPAIRABLE:
        if find_affirmed(pattern, text, starts):
            issues.append(f"{label.capitalize()} : {fix}.")
        masked = _mask(masked, pattern)
    for pattern, label in _COSMETIC:
        if find_affirmed(pattern, text, starts):
            warnings.append(f"Défaut mineur : {label}.")
        masked = _mask(masked, pattern)

    has_symptom = find_affirmed(SYMPTOMS, masked, starts) is not None
    if issues:
        status = ConditionStatus.REPAIRABLE
    elif has_symptom:
        return ConditionReport(
            ConditionStatus.DEFECTIVE,
            issues=["annoncé HS ou en panne sans cause facilement réparable identifiée"],
        )
    else:
        status = ConditionStatus.OK

    positives = []
    for pattern, label in _POSITIVES:
        match = find_affirmed(pattern, text, starts)
        if match and "plus" not in text[: match.start()].split()[-2:] and label not in positives:
            positives.append(label)
    if "Annoncé neuf ou jamais utilisé" in positives and "État comme neuf" in positives:
        positives.remove("Annoncé neuf ou jamais utilisé")
    warnings += [label for pattern, label in _RISKS if find_affirmed(pattern, text, starts)]

    if listing.condition:
        vinted_state = normalize(listing.condition)
        if vinted_state in VINTED_POSITIVE:
            positives.append(f"État indiqué : {listing.condition}")
        elif vinted_state in VINTED_RISKY:
            warnings.append(f"État indiqué : {listing.condition}")

    return ConditionReport(status, issues=issues, positives=positives, warnings=warnings)
