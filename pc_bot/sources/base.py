"""Interface commune des plateformes d'annonces."""

from __future__ import annotations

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


def to_float(value: Any) -> float | None:
    """Convertit "180.0", 180, {"amount": "180.0"} ou [180] en float."""
    if isinstance(value, dict):
        value = value.get("amount")
    if isinstance(value, list):
        value = value[0] if value else None
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None
