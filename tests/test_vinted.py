import json
from datetime import UTC, datetime

from fakes import FakeClient, FakeResponse, fixture_text

from pc_bot.config import Search
from pc_bot.sources.vinted import (
    VintedSource,
    extract_catalog_items,
    extract_description,
    parse_item,
)

CATALOG = json.loads(fixture_text("vinted_catalog.json"))
PAGE = fixture_text("vinted_catalog_page.html")
API = {"mode": "api"}


def test_parse_item_with_price_object():
    listing = parse_item(CATALOG["items"][0])
    assert listing.uid == "vinted:5123456789"
    assert listing.price == 190
    assert listing.buyer_total == 200.2
    assert listing.condition == "Très bon état"
    assert listing.image_url.endswith("full/1.jpeg")
    assert listing.published_at == datetime.fromtimestamp(1793284800, UTC)
    assert not listing.description_checked


def test_parse_item_with_string_price_and_missing_photo():
    listing = parse_item(CATALOG["items"][1])
    assert listing.price == 70
    assert listing.url == "https://www.vinted.fr/items/5123456790"
    assert listing.seller_is_pro
    assert listing.image_url is None


def test_parse_item_without_price_is_skipped():
    assert parse_item(CATALOG["items"][2]) is None


def test_search_builds_query_and_parses_items():
    client = FakeClient({"/api/v2/catalog/items": FakeResponse(CATALOG)})
    source = VintedSource(client, {"mode": "api", "per_page": 20})
    listings = source.search(Search("rtx", max_price=700))
    assert len(listings) == 2
    homepage, api = client.calls
    assert homepage[1] == "https://www.vinted.fr/"
    params = api[2]["params"]
    assert params["search_text"] == "rtx"
    assert params["price_to"] == 700
    assert params["order"] == "newest_first"
    assert params["per_page"] == 20


def test_expired_token_refreshes_session():
    client = FakeClient({"/api/v2/catalog/items": [401, FakeResponse(CATALOG)]})
    source = VintedSource(client, API)
    assert len(source.search(Search("ryzen"))) == 2
    assert client.resets == 1


def test_enrich_reads_description_from_item_page():
    page = '<meta property="og:description" content="Pins tordus, vendu en l&#39;état">'
    client = FakeClient({"/items/5123456789": FakeResponse(text=page)})
    listing = parse_item(CATALOG["items"][0])
    VintedSource(client, {}).enrich(listing)
    assert listing.description == "Pins tordus, vendu en l'état"
    assert listing.description_checked


def test_extract_description_handles_missing_meta():
    assert extract_description("<html></html>") is None


def test_referer_header_stays_ascii():
    client = FakeClient({"/api/v2/catalog/items": FakeResponse(CATALOG)})
    VintedSource(client, API).search(Search("carte mère"))
    referer = client.calls[-1][2]["headers"]["Referer"]
    assert referer.isascii()
    assert "carte+m%C3%A8re" in referer


def test_extract_items_from_next_flight_data():
    items = extract_catalog_items(PAGE)
    assert [item["id"] for item in items] == [111, 112]


def test_html_search_is_the_default():
    client = FakeClient({"/catalog?": FakeResponse(text=PAGE)})
    listings = VintedSource(client, {}).search(Search("carte mère", max_price=300))
    url = client.calls[-1][1]
    assert url.startswith("https://www.vinted.fr/catalog?") and url.isascii()
    assert "order=newest_first" in url and "price_to=300" in url
    first, second = listings
    assert first.url == "https://www.vinted.fr/items/111-rtx-3070-fe"
    assert first.price == 200 and first.condition == "Très bon état"
    assert second.price == 70


def test_page_without_items_returns_nothing():
    page = '<script>self.__next_f.push([1,"0:{}"])</script>'
    client = FakeClient({"/catalog?": FakeResponse(text=page)})
    assert VintedSource(client, {}).search(Search("rtx")) == []


class RedirectedResponse(FakeResponse):
    def __init__(self, url, text=""):
        super().__init__(text=text)
        self.url = url


def test_removed_item_redirecting_home_is_unavailable():
    home = '<meta name="description" content="Vinted : achète et vends">'
    client = FakeClient({"/items/5123456789": RedirectedResponse("https://www.vinted.fr/", home)})
    listing = parse_item(CATALOG["items"][0])
    VintedSource(client, {}).enrich(listing)
    assert listing.unavailable
    assert listing.description == ""


def test_item_page_keeps_listing_available():
    page = '<meta name="description" content="Très bon état">'
    url = "https://www.vinted.fr/items/5123456789-carte-graphique"
    client = FakeClient({"/items/5123456789": RedirectedResponse(url, page)})
    listing = parse_item(CATALOG["items"][0])
    VintedSource(client, {}).enrich(listing)
    assert not listing.unavailable
    assert listing.description == "Très bon état"


def test_stale_session_is_renewed_once():
    """Une page sans données (session usée) déclenche une nouvelle session puis un nouvel essai."""
    client = FakeClient({"/catalog?": [FakeResponse(text="<html>vide</html>"),
                                       FakeResponse(text=PAGE)]})
    listings = VintedSource(client, {}).search(Search("rtx"))
    assert len(listings) == 2
    assert client.resets == 1


def test_persistent_empty_pages_are_treated_as_a_block():
    import pytest

    from pc_bot.http import BlockedError

    client = FakeClient({"/catalog?": [FakeResponse(text="<html>vide</html>"),
                                       FakeResponse(text="<html>vide</html>")]})
    with pytest.raises(BlockedError):
        VintedSource(client, {}).search(Search("rtx"))


def test_genuine_empty_search_is_not_a_block():
    empty = '<script>self.__next_f.push([1,"0:[]"])</script>'
    client = FakeClient({"/catalog?": FakeResponse(text=empty)})
    source = VintedSource(client, {})
    assert source.search(Search("rtx 9090")) == []
    assert client.resets == 1  # une nouvelle session par précaution...
    assert source.search(Search("rtx 9091")) == []
    assert client.resets == 1  # ...mais pas à chaque recherche vide


def test_empty_catalog_from_worn_session_is_retried_with_new_session():
    """Panne du 03/11/2026 : pages catalogue valides mais vides jusqu'à des cookies neufs."""
    empty = '<script>self.__next_f.push([1,"0:[]"])</script>'
    client = FakeClient({"/catalog?": [FakeResponse(text=empty), FakeResponse(text=PAGE)]})
    assert len(VintedSource(client, {}).search(Search("ddr4"))) == 2
    assert client.resets == 1


def test_enrich_reads_reputation_and_detects_sold_items():
    import json

    def page(can_buy):
        flag = "true" if can_buy else "false"
        data = json.dumps(f'{{"id":"5123456789","can_buy":{flag},"instant_buy":{flag},'
                          f'"is_hidden":false,"is_reserved":false}}'
                          ',{"feedback_count":0,"feedback_reputation":0}')
        return (f'<meta name="description" content="Neuve"><script>'
                f'self.__next_f.push([1,{data}])</script>')

    url = "https://www.vinted.fr/items/5123456789-carte"
    active = parse_item(CATALOG["items"][0])
    VintedSource(FakeClient({"/items/": RedirectedResponse(url, page(True))}), {}).enrich(active)
    assert active.seller_reviews == 0 and not active.unavailable
    sold = parse_item(CATALOG["items"][0])
    VintedSource(FakeClient({"/items/": RedirectedResponse(url, page(False))}), {}).enrich(sold)
    assert sold.unavailable
