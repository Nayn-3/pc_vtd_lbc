import json
from datetime import UTC, datetime

from fakes import FakeClient, FakeResponse, fixture_text

from pc_bot.config import Search
from pc_bot.sources.leboncoin import LeboncoinSource, extract_ads_from_html, parse_ad

DATA = json.loads(fixture_text("leboncoin_search.json"))


def test_parse_ad():
    listing = parse_ad(DATA["ads"][0])
    assert listing.uid == "leboncoin:2876543210"
    assert listing.price == 140
    assert listing.location == "Lyon 69003"
    assert listing.image_url.endswith("large.jpg")
    assert "facture" in listing.description
    assert listing.published_at.astimezone(UTC) == datetime(2026, 10, 29, 13, 5, 12, tzinfo=UTC)


def test_parse_ad_with_cents_and_pro_owner():
    listing = parse_ad(DATA["ads"][1])
    assert listing.price == 185
    assert listing.seller_is_pro
    assert listing.image_url is None
    assert listing.url.endswith("2876543211")


def test_api_payload_filters_shipping_and_title():
    source = LeboncoinSource(FakeClient({}), {"shippable_only": True, "category": None})
    payload = source.build_payload(Search("rtx", max_price=700))
    filters = payload["filters"]
    assert filters["location"] == {"shippable": True}
    assert filters["keywords"] == {"text": "rtx", "type": "subject"}
    assert filters["ranges"]["price"] == {"min": 5, "max": 700}
    assert "category" not in filters
    assert payload["sort_by"] == "time"


def test_api_search():
    client = FakeClient({"api.leboncoin.fr": FakeResponse(DATA)})
    listings = LeboncoinSource(client, {"mode": "api"}).search(Search("ryzen"))
    assert [listing.id for listing in listings] == ["2876543210", "2876543211"]
    method, url, kwargs = client.calls[-1]
    assert method == "POST"
    assert kwargs["headers"]["api_key"]
    assert json.loads(kwargs["data"])["filters"]["keywords"]["text"] == "ryzen"


def test_html_mode_reads_next_data():
    page = ('<html><script id="__NEXT_DATA__" type="application/json">'
            + json.dumps({"props": {"pageProps": {"searchData": DATA}}})
            + "</script></html>")
    client = FakeClient({"/recherche?": FakeResponse(text=page)})
    source = LeboncoinSource(client, {})
    assert len(source.search(Search("b550", max_price=200))) == 2
    url = client.calls[-1][1]
    assert "shippable=1" in url and "price=5-200" in url and "text=b550" in url
    assert "search_in=subject" in url


def test_html_fallback_finds_ads_anywhere():
    page = ('<script id="__NEXT_DATA__" type="application/json">'
            + json.dumps({"props": {"pageProps": {"other": {"list": DATA["ads"]}}}})
            + "</script>")
    assert [ad["list_id"] for ad in extract_ads_from_html(page)] == [2876543210, 2876543211]


def test_html_without_data_returns_nothing():
    assert extract_ads_from_html("<html></html>") == []
