"""Connecteur Leboncoin : page de résultats du site (par défaut) ou API de recherche."""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from ..config import Search
from ..http import HTTPStatusError
from ..models import Listing
from .base import Source, to_float
from .embedded import collect, next_data, walk_dicts

log = logging.getLogger(__name__)

SITE = "https://www.leboncoin.fr"
API_URL = "https://api.leboncoin.fr/finder/search"
# Clé publique utilisée par le site web lui-même.
API_KEY = "ba0c2dad52b3ec"
PARIS = ZoneInfo("Europe/Paris")
SESSION_MAX_AGE = 45 * 60


class LeboncoinSource(Source):
    name = "leboncoin"

    def __init__(self, client, config: dict[str, Any]):
        super().__init__(client, config)
        self._session_started: float | None = None

    def _ensure_session(self) -> None:
        """Visite la page d'accueil pour obtenir les cookies anti-bot, comme un navigateur."""
        if (self._session_started is None
                or time.monotonic() - self._session_started > SESSION_MAX_AGE):
            self.client.get(f"{SITE}/", headers={"Accept": "text/html"})
            self._session_started = time.monotonic()

    def search(self, search: Search) -> list[Listing]:
        self._ensure_session()
        if self.config.get("mode", "html") == "api":
            ads = self._search_api(search)
        else:
            ads = self._search_html(search)
        if self.config.get("shippable_only", True):
            # Le filtre de l'URL n'est pas toujours appliqué par le site : on revérifie.
            ads = [ad for ad in ads if is_shippable(ad)]
        return [listing for ad in ads if (listing := parse_ad(ad))]

    def build_payload(self, search: Search) -> dict[str, Any]:
        price_range: dict[str, int] = {"min": 5}
        if search.max_price:
            price_range["max"] = int(search.max_price)
        keywords: dict[str, str] = {"text": search.query}
        if self.config.get("title_only", True):
            keywords["type"] = "subject"
        filters: dict[str, Any] = {
            "enums": {"ad_type": ["offer"]},
            "keywords": keywords,
            "ranges": {"price": price_range},
        }
        if self.config.get("shippable_only", True):
            filters["location"] = {"shippable": True}
        if self.config.get("category"):
            filters["category"] = {"id": str(self.config["category"])}
        return {
            "filters": filters,
            "limit": self.config.get("limit", 35),
            "limit_alu": 0,
            "offset": 0,
            "sort_by": "time",
            "sort_order": "desc",
            "owner_type": "all",
        }

    def _search_api(self, search: Search) -> list[dict[str, Any]]:
        headers = {
            "Accept": "*/*",
            "Content-Type": "application/json",
            "Origin": SITE,
            "Referer": f"{SITE}/",
            "api_key": API_KEY,
        }
        response = self.client.post(API_URL, data=json.dumps(self.build_payload(search)),
                                    headers=headers)
        return response.json().get("ads") or []

    def check_availability(self, listing_id: str, url: str) -> str | None:
        try:
            page = self.client.get(url, headers={"Accept": "text/html", "Referer": f"{SITE}/"})
        except HTTPStatusError as exc:
            return "gone" if exc.status in (404, 410) else None
        return availability_from_page(listing_id, page.text)

    def build_search_url(self, search: Search) -> str:
        params: dict[str, Any] = {"text": search.query, "sort": "time", "order": "desc"}
        if self.config.get("title_only", True):
            params["search_in"] = "subject"
        if self.config.get("shippable_only", True):
            params["shippable"] = 1
        if search.max_price:
            params["price"] = f"5-{int(search.max_price)}"
        if self.config.get("category"):
            params["category"] = self.config["category"]
        return f"{SITE}/recherche?{urlencode(params)}"

    def _search_html(self, search: Search) -> list[dict[str, Any]]:
        page = self.client.get(self.build_search_url(search),
                               headers={"Accept": "text/html", "Referer": f"{SITE}/"})
        ads = extract_ads_from_html(page.text)
        if not ads:
            log.warning("leboncoin : aucune annonce trouvée dans la page pour « %s »",
                        search.query)
        return ads


def extract_ads_from_html(page: str) -> list[dict[str, Any]]:
    data = next_data(page)
    if data is None:
        return []
    search_data = data.get("props", {}).get("pageProps", {}).get("searchData") or {}
    if search_data.get("ads"):
        return search_data["ads"]
    # Structure de page différente : on cherche toute annonce ayant un identifiant et un titre.
    found = collect(iter([data]), lambda ad: "list_id" in ad and "subject" in ad, "list_id")
    return list(found.values())


# Bandeau d'état affiché sur l'annonce (texte rendu entre deux balises ; les mêmes phrases
# figurent aussi dans les traductions de la page, entre guillemets, d'où le « > » exigé).
TRANSACTION_BANNERS = (
    (re.compile(r">\s*Article vendu\s*<"), "sold"),
    # Achat en cours : pas encore une vente. Les arnaques passent souvent par cet état (prix
    # attirant), puis le vendeur annule pour demander un virement et l'annonce revient.
    (re.compile(r">\s*Un achat est en cours sur cet article\s*<"), "active"),
    (re.compile(r">\s*Annonce actuellement en pause\s*<"), "active"),
)
AD_PAGE = "/ad/[cat]/[id]"


def availability_from_page(listing_id: str, page: str) -> str | None:
    for pattern, status in TRANSACTION_BANNERS:
        if pattern.search(page):
            return status
    data = next_data(page)
    if data is None:
        return None  # page inattendue : on ne conclut rien
    ad = next((d for d in walk_dicts(data) if str(d.get("list_id")) == listing_id), None)
    if ad is None:
        props = data.get("props", {}).get("pageProps", {})
        if data.get("page") == AD_PAGE or props.get("ad", "absent") is None:
            return "gone"  # « Annonce introuvable » : page d'annonce sans annonce
        return None  # autre page (accueil, captcha…) : on ne conclut rien
    status = str(ad.get("status") or "active").lower()
    if status == "active":
        return "active"
    return "sold" if "sold" in status else "gone"


def ad_attributes(ad: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {a["key"]: a for a in ad.get("attributes") or [] if isinstance(a, dict) and "key" in a}


def is_shippable(ad: dict[str, Any]) -> bool:
    """Faux si l'annonce est en main propre uniquement (vrai si l'information manque)."""
    attributes = ad_attributes(ad)
    if "shippable" in attributes:
        return str(attributes["shippable"].get("value")).lower() == "true"
    if "shipping_type" in attributes:
        return attributes["shipping_type"].get("value") != "face_to_face"
    return True


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=PARIS)
    except ValueError:
        return None


def parse_ad(ad: dict[str, Any]) -> Listing | None:
    price = to_float(ad.get("price"))
    if price is None and ad.get("price_cents"):
        price = ad["price_cents"] / 100
    ad_id = ad.get("list_id")
    if price is None or not ad_id or not ad.get("subject"):
        return None
    images = ad.get("images") or {}
    image = (images.get("urls_large") or images.get("urls") or [images.get("thumb_url")])[0]
    location = ad.get("location") or {}
    city = " ".join(filter(None, [location.get("city"), location.get("zipcode")]))
    owner = ad.get("owner") or {}
    attributes = ad_attributes(ad)
    condition = attributes.get("condition") or {}
    reviews = to_float((attributes.get("rating_count") or {}).get("value"))
    rating = to_float((attributes.get("rating_score") or {}).get("value"))
    if rating is not None and rating > 1:
        rating /= 5  # note sur 5 ramenée entre 0 et 1
    return Listing(
        source="leboncoin",
        id=str(ad_id),
        title=ad["subject"],
        price=price,
        url=ad.get("url") or f"{SITE}/ad/informatique/{ad_id}",
        description=ad.get("body") or "",
        image_url=image,
        location=city or None,
        published_at=_parse_date(ad.get("first_publication_date") or ad.get("index_date")),
        seller=owner.get("name"),
        seller_is_pro=owner.get("type") == "pro",
        seller_reviews=int(reviews) if reviews is not None else None,
        seller_rating=rating,
        condition=condition.get("value_label"),
    )
