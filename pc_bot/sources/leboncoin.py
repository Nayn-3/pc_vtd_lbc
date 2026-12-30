"""Connecteur Leboncoin : page de résultats du site (par défaut) ou API de recherche."""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import date, datetime
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from ..config import Search
from ..http import HTTPStatusError
from ..models import Listing
from ..text import normalize
from .base import Source, to_float
from .embedded import collect, next_data, walk_dicts

log = logging.getLogger(__name__)

SITE = "https://www.leboncoin.fr"
API_URL = "https://api.leboncoin.fr/finder/search"
# Clé publique utilisée par le site web lui-même.
API_KEY = "ba0c2dad52b3ec"
PARIS = ZoneInfo("Europe/Paris")
SESSION_MAX_AGE = 45 * 60
# Modes d'envoi (hors « face_to_face », main propre). Le site ignore désormais
# « shippable=1 » dans l'URL (relevé le 30/12/2026 : ~40 % de main propre par page).
SHIPPING_TYPES = "mondial_relay,colissimo,shop2shop,courrier_suivi,click_and_collect"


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

    def enrich(self, listing: Listing) -> None:
        """Ouvre l'annonce : réputation du vendeur (avis, ancienneté du compte) et état."""
        if not self.config.get("fetch_descriptions", True) or listing.seller_checked:
            return
        try:
            page = self.client.get(listing.url, headers={"Accept": "text/html",
                                                         "Referer": f"{SITE}/"})
        except HTTPStatusError as exc:
            if exc.status in (404, 410):
                listing.unavailable = True
            log.info("leboncoin : annonce %s non lue (%s)", listing.uid, exc)
            return
        if availability_from_page(listing.id, page.text) in ("sold", "gone"):
            listing.unavailable = True
            return
        ad, _ = find_ad(listing.id, page.text)
        if ad is not None and ad.get("body"):
            listing.description = ad["body"]
        reviews, rating, since = seller_reputation(page.text)
        if reviews is not None and listing.seller_reviews is None:
            listing.seller_reviews, listing.seller_rating = reviews, rating
        listing.seller_since = since or listing.seller_since
        listing.seller_checked = True

    def build_search_url(self, search: Search) -> str:
        params: dict[str, Any] = {"text": search.query, "sort": "time", "order": "desc"}
        if self.config.get("title_only", True):
            params["search_in"] = "subject"
        if self.config.get("shippable_only", True):
            params["shipping_type"] = SHIPPING_TYPES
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


def find_ad(listing_id: str, page: str) -> tuple[dict[str, Any] | None, str | None]:
    """(annonce, None) si la page la contient ; sinon (None, "gone") pour une annonce
    introuvable, ou (None, None) quand la page ne permet pas de conclure."""
    data = next_data(page)
    if data is None:
        return None, None
    ad = next((d for d in walk_dicts(data) if str(d.get("list_id")) == listing_id), None)
    if ad is not None:
        return ad, None
    props = data.get("props", {}).get("pageProps", {})
    if data.get("page") == AD_PAGE or props.get("ad", "absent") is None:
        return None, "gone"  # « Annonce introuvable » : page d'annonce sans annonce
    return None, None  # autre page (accueil, captcha…)


def availability_from_page(listing_id: str, page: str) -> str | None:
    ad, missing = find_ad(listing_id, page)
    if ad is not None:
        # État de la transaction (relevé le 24/11/2026 : « pending » pendant un achat en
        # cours). Un achat en cours n'est pas une vente : les arnaques y passent souvent avant
        # que le vendeur annule pour réclamer un virement.
        transaction = str((ad_attributes(ad).get("transaction_status") or {}).get("value")
                          or "").lower()
        if transaction == "sold":
            return "sold"
        if transaction:
            return "active"
    for pattern, status in TRANSACTION_BANNERS:
        if pattern.search(page):
            return status
    if ad is None:
        return missing
    status = str(ad.get("status") or "active").lower()
    if status == "active":
        return "active"
    return "sold" if "sold" in status else "gone"


RATING = re.compile(r"Utilisateur noté ([\d.,]+) sur cinq, sur la base de (\d+) avis")
MEMBER_SINCE = re.compile(r">\s*Membre depuis (\w+) (\d{4})\s*<")
MONTHS = {name: i for i, name in enumerate(
    ["janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet", "aout", "septembre",
     "octobre", "novembre", "decembre"], start=1)}


def seller_reputation(page: str) -> tuple[int | None, float | None, date | None]:
    """(nombre d'avis, note de 0 à 1, date de création du compte) du vendeur.

    Lu dans le bloc vendeur de l'annonce, entre le lien vers son profil et « Membre
    depuis … ». Un bloc vendeur sans note signifie aucun avis ; sans bloc, tout est inconnu.
    """
    start = page.find("/profile/")
    member = MEMBER_SINCE.search(page, start) if start >= 0 else None
    if member is None:
        return None, None, None
    month = MONTHS.get(normalize(member.group(1)))
    since = date(int(member.group(2)), month, 1) if month else None
    rating = RATING.search(page, start, member.start())
    if rating is None:
        return 0, None, since
    score = float(rating.group(1).replace(",", ".")) / 5
    return int(rating.group(2)), score, since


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
        # Avis et ancienneté du compte : lus sur la page de l'annonce si elle est intéressante.
        seller_checked=False,
    )
