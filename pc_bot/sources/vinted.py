"""Connecteur Vinted (API JSON utilisée par le site web)."""

from __future__ import annotations

import html
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from ..config import Search
from ..http import HTTPStatusError
from ..models import Listing
from .base import Source, to_float

log = logging.getLogger(__name__)

SESSION_MAX_AGE = 45 * 60
META_DESCRIPTION = re.compile(
    r'<meta[^>]+(?:property="og:description"|name="description")[^>]+content="([^"]*)"', re.I
)


class VintedSource(Source):
    name = "vinted"

    def __init__(self, client, config: dict[str, Any]):
        super().__init__(client, config)
        self.base_url = f"https://{config.get('domain', 'www.vinted.fr')}"
        self._session_started: float | None = None

    def _ensure_session(self, force: bool = False) -> None:
        """Visite la page d'accueil pour obtenir les cookies, comme un navigateur."""
        expired = (self._session_started is None
                   or time.monotonic() - self._session_started > SESSION_MAX_AGE)
        if force or expired:
            if force:
                self.client.reset_session()
            self.client.get(f"{self.base_url}/", headers={"Accept": "text/html"})
            self._session_started = time.monotonic()

    def _api_get(self, path: str, params: dict[str, Any], referer: str) -> dict[str, Any]:
        self._ensure_session()
        headers = {"Accept": "application/json, text/plain, */*", "Referer": referer}
        try:
            response = self.client.get(f"{self.base_url}{path}", params=params, headers=headers)
        except HTTPStatusError as exc:
            if exc.status != 401:
                raise
            log.info("vinted : jeton expiré, nouvelle session")
            self._ensure_session(force=True)
            response = self.client.get(f"{self.base_url}{path}", params=params, headers=headers)
        return response.json()

    def search(self, search: Search) -> list[Listing]:
        params: dict[str, Any] = {
            "page": 1,
            "per_page": self.config.get("per_page", 48),
            "search_text": search.query,
            "order": "newest_first",
            "currency": "EUR",
        }
        if search.max_price:
            params["price_to"] = int(search.max_price)
        # Les en-têtes HTTP doivent rester en ASCII : la requête est encodée ("carte mère").
        referer = f"{self.base_url}/catalog?{urlencode({'search_text': search.query})}"
        data = self._api_get("/api/v2/catalog/items", params, referer)
        listings = []
        for item in data.get("items", []):
            listing = parse_item(item, self.base_url)
            if listing:
                listings.append(listing)
        return listings

    def enrich(self, listing: Listing) -> None:
        if not self.config.get("fetch_descriptions", True) or listing.description_checked:
            return
        try:
            page = self.client.get(listing.url, headers={"Accept": "text/html"})
            description = extract_description(page.text)
        except HTTPStatusError as exc:
            log.info("vinted : description indisponible pour %s (%s)", listing.uid, exc)
            return
        if description:
            listing.description = description
            listing.description_checked = True


def parse_item(item: dict[str, Any], base_url: str = "https://www.vinted.fr") -> Listing | None:
    price = to_float(item.get("price"))
    if price is None or not item.get("id") or not item.get("title"):
        return None
    photo = item.get("photo") or {}
    timestamp = (photo.get("high_resolution") or {}).get("timestamp")
    user = item.get("user") or {}
    return Listing(
        source="vinted",
        id=str(item["id"]),
        title=item["title"],
        price=price,
        url=item.get("url") or f"{base_url}/items/{item['id']}",
        description=item.get("description") or "",
        image_url=photo.get("full_size_url") or photo.get("url"),
        published_at=datetime.fromtimestamp(timestamp, UTC) if timestamp else None,
        buyer_total=to_float(item.get("total_item_price")),
        condition=item.get("status"),
        seller=user.get("login"),
        seller_is_pro=bool(user.get("business") or item.get("is_business")),
        description_checked=bool(item.get("description")),
    )


def extract_description(page: str) -> str | None:
    match = META_DESCRIPTION.search(page)
    return html.unescape(match.group(1)).strip() if match else None
