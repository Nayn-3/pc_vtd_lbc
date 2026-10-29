"""Outils de normalisation et de recherche dans le texte des annonces."""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM = re.compile(r"[^a-z0-9+]+")
NEGATIONS = {"pas", "aucun", "aucune", "sans", "jamais", "ni", "zero", "non", "0"}


def normalize(text: str) -> str:
    """Minuscules, sans accents, ponctuation remplacée par des espaces."""
    text = unicodedata.normalize("NFKD", text.lower().replace("×", "x"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return _NON_ALNUM.sub(" ", text).strip()


def preceding_words(text: str, start: int, count: int = 3) -> list[str]:
    return text[:start].split()[-count:]


def is_negated(text: str, start: int, window: int = 3) -> bool:
    """Vrai si l'un des ``window`` mots précédant ``start`` est une négation."""
    return any(word in NEGATIONS for word in preceding_words(text, start, window))


def find_affirmed(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    """Première occurrence de ``pattern`` qui n'est pas précédée d'une négation."""
    for match in pattern.finditer(text):
        if not is_negated(text, match.start()):
            return match
    return None
