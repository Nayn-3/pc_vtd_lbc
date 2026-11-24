"""Signaux d'arnaque : vendeur Leboncoin, paiement hors plateforme, « lire la description »."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from pc_bot.analyzer import account_age_months
from pc_bot.models import Category, Component, Listing
from pc_bot.pricing import PriceEngine
from pc_bot.sources.leboncoin import (
    LeboncoinSource,
    availability_from_page,
    parse_ad,
    seller_reputation,
)


def listing(title, price, description="", uid="1", **kwargs):
    return Listing("leboncoin", uid, title, price, "https://x", description, **kwargs)


# -- Leboncoin : état de la transaction et réputation du vendeur ------------------------

def ad_page(attributes=(), seller_block=""):
    """Page d'annonce réduite à sa structure (relevée le 24/11/2026)."""
    ad = {"list_id": 7, "subject": "RTX 3070", "status": "active", "body": "Très bon état",
          "attributes": [{"key": k, "value": v} for k, v in attributes]}
    data = {"page": "/ad/[cat]/[id]", "props": {"pageProps": {"ad": ad}}}
    return (f"<body>{seller_block}<script id=\"__NEXT_DATA__\">{json.dumps(data)}</script>"
            "</body>")


SELLER = ('<a href="https://www.leboncoin.fr/profile/e51febfe/offers">Eric.fn</a><button>'
          '<div data-spark-component="rating-display" aria-label="Utilisateur noté 4.5 sur '
          'cinq, sur la base de 8 avis"></div></button><ul><li><p class="text-body-2">Membre '
          'depuis juillet 2022</p></li></ul>'
          # Une autre note plus bas (vendeur d'une annonce similaire) : à ignorer.
          '<div aria-label="Utilisateur noté 4.7 sur cinq, sur la base de 16 avis"></div>')
NEW_SELLER = ('<a href="https://www.leboncoin.fr/profile/abc/offers">neuf2026</a>'
              '<p>Membre depuis novembre 2026</p>'
              '<div aria-label="Utilisateur noté 4.7 sur cinq, sur la base de 16 avis"></div>')


@pytest.mark.parametrize(("status", "expected"), [("sold", "sold"), ("pending", "active"),
                                                  ("paused", "active")])
def test_leboncoin_transaction_status(status, expected):
    assert availability_from_page("7", ad_page([("transaction_status", status)])) == expected


def test_leboncoin_seller_reputation():
    assert seller_reputation(SELLER) == (8, 0.9, date(2022, 7, 1))
    # Bloc vendeur sans note : aucun avis (la note plus bas est celle d'un autre vendeur).
    assert seller_reputation(NEW_SELLER) == (0, None, date(2026, 11, 1))
    assert seller_reputation("<html></html>") == (None, None, None)


class FakeClient:
    def __init__(self, page):
        self.page = page

    def get(self, url, **kwargs):
        return type("Response", (), {"text": self.page, "url": url})()


def test_leboncoin_enrich_reads_seller():
    ad = {"list_id": 7, "subject": "RTX 3070", "price": [200], "body": "Très bon état"}
    item = parse_ad(ad)
    assert not item.seller_checked  # à lire sur la page si l'annonce est intéressante
    LeboncoinSource(FakeClient(ad_page(seller_block=NEW_SELLER)), {}).enrich(item)
    assert item.seller_checked
    assert (item.seller_reviews, item.seller_since) == (0, date(2026, 11, 1))
    sold = parse_ad(ad)
    LeboncoinSource(FakeClient(ad_page([("transaction_status", "sold")], SELLER)), {}).enrich(sold)
    assert sold.unavailable


# -- Règles de l'analyse ------------------------------------------------------------------

def test_account_age():
    today = datetime(2026, 11, 24, tzinfo=UTC)
    assert account_age_months(listing("x", 1, seller_since=date(2026, 10, 1)), today) == 1
    assert account_age_months(listing("x", 1, seller_since=date(2022, 7, 1)), today) == 52
    assert account_age_months(listing("x", 1), today) is None


def test_new_account_selling_cheap_is_rejected(analyzer):
    recent = date.today().replace(day=1)
    ev = analyzer.evaluate(listing("MSI RTX 3070 Gaming X Trio", 180, seller_since=recent,
                                   seller_reviews=3))
    assert not ev.is_deal and "compte créé" in ev.rejection and ev.suspicious
    old = analyzer.evaluate(listing("MSI RTX 3070 Gaming X Trio", 180,
                                    seller_since=date(2020, 1, 1), seller_reviews=3))
    assert old.is_deal, old.rejection


@pytest.mark.parametrize("description", [
    "Paiement par virement uniquement, envoi rapide",
    "Contactez-moi sur WhatsApp au 06...",
    "Paypal entre amis accepté",
    "Je préfère un règlement hors plateforme",
])
def test_off_platform_payment_is_rejected(analyzer, description):
    ev = analyzer.evaluate(listing("MSI RTX 3070 Gaming X Trio", 180, description))
    assert not ev.is_deal and "hors plateforme" in ev.rejection and ev.suspicious


def test_refusing_off_platform_payment_is_fine(analyzer):
    ev = analyzer.evaluate(listing("MSI RTX 3070 Gaming X Trio", 180,
                                   "Pas de virement ni de WhatsApp, paiement sécurisé uniquement"))
    assert ev.is_deal, ev.rejection


def test_read_description_with_big_discount(analyzer):
    """Vu le 07/11/2026 : « RX 9070 XT (lire description) » « vendue » 350 €."""
    ev = analyzer.evaluate(listing("RTX 3070 (lire description)", 120))
    assert not ev.is_deal and "lire la description" in ev.rejection and ev.suspicious
    ok = analyzer.evaluate(listing("RTX 3070 lire la description", 180))  # rabais modéré
    assert "lire la description" not in (ok.rejection or "")


# -- Fenêtre récente pour la médiane ------------------------------------------------------

GPU = Component(Category.GPU, "gpu:rtx 3070", "RTX 3070", 250)


def test_recent_window_follows_a_rising_market(storage):
    engine = PriceEngine(storage, history_days=30, min_samples=5, recent_days=14)
    old = datetime.now(UTC) - timedelta(days=25)
    for i in range(10):
        storage.record_price(f"old{i}", GPU.key, 250, old)
    for i in range(5):
        storage.record_price(f"new{i}", GPU.key, 350)
    # 5 annonces récentes : pas assez pour la fenêtre courte (8), médiane sur 30 jours.
    assert engine.reference(GPU).value == 250
    for i in range(5, 8):
        storage.record_price(f"new{i}", GPU.key, 350)
    ref = engine.reference(GPU)
    assert ref.value == 350 and "sur 14 j" in ref.source
    no_recent = PriceEngine(storage, history_days=30, min_samples=5, recent_days=None)
    assert no_recent.reference(GPU).value == 250
