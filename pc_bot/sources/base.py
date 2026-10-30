"""Interface commune des plateformes d'annonces."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import Any

from ..config import Search
from ..http import PoliteClient
from ..models import Listing


class Source(ABC):
    name: str

    def __init__(self, client: PoliteClient, config: dict[str, Any]):
        self.client = client
        self.config = config

    @abstractmethod
    def search(self, search: Search) -> list[Listing]:
        """Annonces les plus récentes correspondant à la recherche."""

    def enrich(self, listing: Listing) -> None:  # noqa: B027 - implémentation optionnelle
        """Complète une annonce (description...) avant la décision finale."""

    def check_availability(self, listing_id: str, url: str) -> str | None:
        """État d'une annonce déjà vue : "active", "sold", "gone" ou None si inconnu."""
        return None


def to_float(value: Any) -> float | None:
    """Convertit "180.0", "180,00 €", 180, {"amount": "180.0"} ou [180] en float."""
    if isinstance(value, dict):
        value = value.get("amount")
    if isinstance(value, list):
        value = value[0] if value else None
    if value in (None, ""):
        return None
    if isinstance(value, int | float):
        return float(value)
    # "180.0", "180,00 €", "1 234,50 €"
    text = re.sub(r"[^\d,.]", "", str(value)).replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None
