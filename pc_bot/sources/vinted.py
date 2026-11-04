"""Connecteur Vinted : page catalogue du site (par défaut) ou ancienne API JSON."""

from __future__ import annotations

import html
import json
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from ..config import Search
from ..http import BlockedError, HTTPStatusError
from ..models import Listing
from .base import Source, to_float
from .embedded import collect, flight_text, json_objects_at, json_values_at

log = logging.getLogger(__name__)

SESSION_MAX_AGE = 45 * 60
# Une recherche sans aucun résultat peut venir d'une session « grillée » : Vinted renvoie
# alors une vraie page catalogue, mais vide (5 h 20 sans annonce le 03/11/2026, réglé par un
# simple redémarrage). On repart de cookies neufs, au plus une fois par intervalle pour ne
# pas recréer une session à chaque recherche réellement vide.
EMPTY_RESET_INTERVAL = 15 * 60
# État d'un article dans les données de sa page (relevé sur une vraie annonce vendue le
# 02/11/2026) : vendu => "can_buy":false et "instant_buy":false ; masqué => "is_hidden":true.
SELLER_REVIEWS = re.compile(r'"feedback_count"\s*:\s*(\d+)')
SELLER_RATING = re.compile(r'"feedback_reputation"\s*:\s*([\d.]+)')
META_DESCRIPTION = re.compile(
    r'<meta[^>]+(?:property="og:description"|name="description")[^>]+content="([^"]*)"', re.I
)


class VintedSource(Source):
    name = "vinted"

    def __init__(self, client, config: dict[str, Any]):
        super().__init__(client, config)
        self.base_url = f"https://{config.get('domain', 'www.vinted.fr')}"
        self._session_started: float | None = None
        self._last_empty_reset: float | None = None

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
        if self.config.get("mode", "html") == "api":
            items = self._search_api(search)
        else:
            items = self._search_html(search)
        listings = []
        for item in items:
            listing = parse_item(item, self.base_url)
            if listing:
                listings.append(listing)
        return listings

    def _search_html(self, search: Search) -> list[dict[str, Any]]:
        """Lit les annonces intégrées dans la page catalogue, comme un visiteur."""
        self._ensure_session()
        params: dict[str, Any] = {"search_text": search.query, "order": "newest_first"}
        if search.max_price:
            params["price_to"] = int(search.max_price)
        url = f"{self.base_url}/catalog?{urlencode(params)}"
        headers = {"Accept": "text/html", "Referer": f"{self.base_url}/"}
        page = self.client.get(url, headers=headers)
        if not has_catalog_data(page.text):
            # Session usée (cookies expirés ou signalés) : Vinted renvoie une page sans
            # données. On repart d'une session neuve et on réessaie une fois.
            log.info("vinted : page sans données pour « %s », nouvelle session", search.query)
            self._ensure_session(force=True)
            page = self.client.get(url, headers=headers)
            if not has_catalog_data(page.text):
                raise BlockedError("vinted renvoie des pages sans annonces (session refusée)")
        items = extract_catalog_items(page.text)
        now = time.monotonic()
        if not items and (self._last_empty_reset is None
                          or now - self._last_empty_reset > EMPTY_RESET_INTERVAL):
            log.info("vinted : aucune annonce pour « %s », nouvelle session et nouvel essai",
                     search.query)
            self._last_empty_reset = now
            self._ensure_session(force=True)
            page = self.client.get(url, headers=headers)
            items = extract_catalog_items(page.text) if has_catalog_data(page.text) else []
        if not items:
            log.info("vinted : aucune annonce pour « %s »", search.query)
        return items

    def _search_api(self, search: Search) -> list[dict[str, Any]]:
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
        return self._api_get("/api/v2/catalog/items", params, referer).get("items", [])

    def check_availability(self, listing_id: str, url: str) -> str | None:
        try:
            page = self.client.get(url, headers={"Accept": "text/html"})
        except HTTPStatusError as exc:
            return "gone" if exc.status in (404, 410) else None
        return availability_from_page(listing_id, str(getattr(page, "url", "") or url),
                                      page.text)

    def enrich(self, listing: Listing) -> None:
        if not self.config.get("fetch_descriptions", True) or listing.description_checked:
            return
        try:
            page = self.client.get(listing.url, headers={"Accept": "text/html"})
        except HTTPStatusError as exc:
            if exc.status in (404, 410):
                listing.unavailable = True
            log.info("vinted : description indisponible pour %s (%s)", listing.uid, exc)
            return
        # Une annonce supprimée (souvent une arnaque) redirige vers l'accueil : la
        # description lue serait alors celle du site.
        final_url = str(getattr(page, "url", "") or listing.url)
        if f"/items/{listing.id}" not in final_url:
            log.info("vinted : %s n'est plus disponible (redirigée vers %s)", listing.uid,
                     final_url)
            listing.unavailable = True
            return
        if availability_from_page(listing.id, final_url, page.text) != "active":
            listing.unavailable = True  # déjà vendue ou masquée
            return
        listing.seller_reviews, listing.seller_rating = seller_reputation(page.text)
        description = extract_description(page.text)
        if description:
            listing.description = description
            listing.description_checked = True


FLAG_NAMES = ("can_buy", "instant_buy", "is_hidden", "is_reserved")
_decoder = json.JSONDecoder()


def item_flags(listing_id: str, page: str) -> dict[str, bool]:
    """Indicateurs (can_buy, instant_buy, is_hidden, is_reserved) de l'article lui-même,
    et non des articles « similaires » affichés sur la même page."""
    text = flight_text(page) or page
    for match in re.finditer(rf'"id"\s*:\s*"?{re.escape(listing_id)}"?[,}}]', text):
        # Remonte jusqu'à l'accolade ouvrante de l'objet qui porte cet identifiant.
        start = match.start()
        for _ in range(60):
            start = text.rfind("{", 0, start)
            if start < 0 or match.start() - start > 4000:
                break
            try:
                obj, end = _decoder.raw_decode(text, start)
            except ValueError:
                continue
            if end > match.start() and isinstance(obj, dict) \
                    and str(obj.get("id")) == listing_id and "can_buy" in obj:
                return {k: bool(obj[k]) for k in FLAG_NAMES if isinstance(obj.get(k), bool)}
    return {}


def availability_from_page(listing_id: str, final_url: str, page: str) -> str:
    if f"/items/{listing_id}" not in final_url:
        return "gone"  # supprimé : Vinted redirige vers l'accueil
    flags = item_flags(listing_id, page)
    if flags.get("is_hidden"):
        return "gone"
    if flags.get("is_reserved"):
        return "active"  # réservé : pas encore vendu
    if flags.get("can_buy") is False and flags.get("instant_buy") is False:
        return "sold"
    return "active"


def seller_reputation(page: str) -> tuple[int | None, float | None]:
    """(nombre d'avis, note de 0 à 1) du vendeur, affichés sur la page de l'article."""
    text = flight_text(page) or page
    reviews, rating = SELLER_REVIEWS.search(text), SELLER_RATING.search(text)
    return (int(reviews.group(1)) if reviews else None,
            float(rating.group(1)) if rating else None)


def parse_item(item: dict[str, Any], base_url: str = "https://www.vinted.fr") -> Listing | None:
    price = to_float(item.get("price"))
    if price is None or not item.get("id") or not item.get("title"):
        return None
    photo = item.get("photo") or (item.get("photos") or [None])[0] or {}
    timestamp = (photo.get("high_resolution") or {}).get("timestamp")
    user = item.get("user") or {}
    return Listing(
        source="vinted",
        id=str(item["id"]),
        title=item["title"],
        price=price,
        url=_item_url(item, base_url),
        description=item.get("description") or "",
        image_url=photo.get("full_size_url") or photo.get("url"),
        published_at=datetime.fromtimestamp(timestamp, UTC) if timestamp else None,
        buyer_total=to_float(item.get("total_item_price")),
        condition=item.get("status"),
        seller=user.get("login"),
        seller_is_pro=bool(user.get("business") or item.get("is_business")),
        description_checked=bool(item.get("description")),
    )


def _item_url(item: dict[str, Any], base_url: str) -> str:
    url = item.get("url") or item.get("path") or f"/items/{item['id']}"
    return url if url.startswith("http") else f"{base_url}{url}"


def has_catalog_data(page: str) -> bool:
    """Vraie page catalogue (flux de données Next.js), même si la recherche est vide."""
    return "self.__next_f.push" in page


def _is_item(value: dict[str, Any]) -> bool:
    return "id" in value and isinstance(value.get("title"), str) and "price" in value


def extract_catalog_items(page: str) -> list[dict[str, Any]]:
    """Annonces présentes dans le flux de données Next.js de la page catalogue."""
    text = flight_text(page) or page
    found = collect(json_values_at(text, r'"items"\s*:\s*(?=\[)'), _is_item, "id")
    if not found:
        found = collect(json_objects_at(text, r'\{"id"\s*:\s*\d+'), _is_item, "id")
    return list(found.values())


def extract_description(page: str) -> str | None:
    match = META_DESCRIPTION.search(page)
    return html.unescape(match.group(1)).strip() if match else None
