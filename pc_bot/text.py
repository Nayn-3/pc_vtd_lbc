"""Outils de normalisation et de recherche dans le texte des annonces."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

_NON_ALNUM = re.compile(r"[^a-z0-9+]+")
NEGATIONS = {"pas", "aucun", "aucune", "sans", "jamais", "ni", "zero", "non", "0"}

# Fin de phrase. Un point entre deux chiffres (« 2.5 ») ou après une lettre seule (« M.2 »)
# n'en est pas une.
_SENTENCE_END = re.compile(r"[!?;\n]|\.(?!(?<=\d\.)\d|(?<=\b\w\.)\d)")
# Une ligne qui finit par l'un de ces mots continue sur la suivante (« aucun / problème »).
_LINE_CONTINUES = NEGATIONS | {"de", "d", "du", "des", "le", "la", "les", "l", "un", "une",
                               "et", "ou", "a", "en", "avec"}


def normalize(text: str) -> str:
    """Minuscules, sans accents, ponctuation remplacée par des espaces."""
    text = unicodedata.normalize("NFKD", text.lower().replace("×", "x"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return _NON_ALNUM.sub(" ", text).strip()


def normalize_sentences(text: str) -> tuple[str, list[int]]:
    """(``normalize(text)``, position du début de chaque phrase dans ce texte).

    Le texte est le même que celui de ``normalize`` : un défaut écrit sur deux lignes
    (« ne fonctionne / plus ») reste reconnu. Les positions bornent les négations.
    """
    text = unicodedata.normalize("NFKD", text)
    sentences: list[str] = []
    joined = False  # la phrase précédente continue sur cette ligne
    start = 0
    for end in [*_SENTENCE_END.finditer(text), None]:
        part = normalize(text[start:end.start() if end else len(text)])
        if part:
            if joined:
                sentences[-1] += f" {part}"
            else:
                sentences.append(part)
        if end:
            start = end.end()
            if part or end.group() != "\n":
                joined = (end.group() == "\n" and bool(part)
                          and part.split()[-1] in _LINE_CONTINUES)
    starts, position = [], 0
    for sentence in sentences:
        starts.append(position)
        position += len(sentence) + 1
    return " ".join(sentences), starts


def preceding_words(text: str, start: int, count: int = 3) -> list[str]:
    return text[:start].split()[-count:]


def is_negated(text: str, start: int, window: int = 3,
               sentence_starts: Sequence[int] = ()) -> bool:
    """Vrai si l'un des ``window`` mots précédant ``start`` est une négation.

    Avec ``sentence_starts``, seuls les mots de la même phrase comptent.
    """
    sentence = max((s for s in sentence_starts if s <= start), default=0)
    return any(word in NEGATIONS
               for word in preceding_words(text[sentence:], start - sentence, window))


def find_affirmed(pattern: re.Pattern[str], text: str,
                  sentence_starts: Sequence[int] = ()) -> re.Match[str] | None:
    """Première occurrence de ``pattern`` qui n'est pas précédée d'une négation."""
    for match in pattern.finditer(text):
        if not is_negated(text, match.start(), sentence_starts=sentence_starts):
            return match
    return None


# Mots qui ne distinguent pas une annonce d'une autre : catégorie, marque du fabricant de la
# puce, état, formules de vente, unités. « Carte graphique RTX 4070 Ti super » n'a aucun
# mot distinctif : deux vendeurs honnêtes peuvent l'écrire au mot près (vu le 09/11/2026).
GENERIC_WORDS = set("""
carte graphique graphics card video scheda grafica tarjeta grafikkarte gpu processeur cpu
processor processore procesador prozessor carte mere motherboard mainboard placa base scheda
madre ram memoire memory memoria barrette barrettes kit lot pack ssd nvme disque alimentation
alim psu boitier case watercooling aio pc gamer gaming ordinateur fixe tour
nvidia geforce amd radeon intel ryzen core ultra ti super xt xtx gre oc
neuf neuve new nuevo nuovo neu occasion usage utilise utilisee tres bon bonne etat parfait
excellent comme fonctionne fonctionnel fonctionnelle teste testee garantie facture boite
origine sous blister scelle vend vends vente a de du des la le les et en avec pour sans the
for with and or ou go gb to tb mhz mo bits bit
""".split())


def distinctive_words(title: str) -> list[str]:
    """Mots propres à cette annonce (marque de carte, gamme, couleur...), hors vocabulaire
    générique et références contenant des chiffres (« 4070 », « 16go »)."""
    return [word for word in normalize(title).split()
            if len(word) >= 3 and word not in GENERIC_WORDS
            and not any(ch.isdigit() for ch in word)]


def is_distinctive_title(title: str) -> bool:
    """Titre assez particulier pour qu'un titre identique désigne la même annonce."""
    return len(distinctive_words(title)) >= 2
