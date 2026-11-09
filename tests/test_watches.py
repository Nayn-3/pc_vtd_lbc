import pytest

from pc_bot.catalog import ComponentCatalog
from pc_bot.pricing import PriceEngine
from pc_bot.watches import Watch, WatchError, WatchService, WatchStore, watch_searches


@pytest.fixture
def service(storage):
    store = WatchStore(":memory:")
    yield WatchService(store, ComponentCatalog.load(), PriceEngine(storage, min_samples=1),
                       max_per_user=2, max_models=3)
    store.close()


def test_add_list_and_remove(service):
    message = service.add("42", "alice", "RTX 5070 Ti", 750)
    assert "RTX 5070 Ti" in message and "750 €" in message
    assert "rtx 5070 ti" in service.describe("42").lower()
    assert service.describe("7") .startswith("Ta liste est vide")
    assert "retiré" in service.remove("42", "rtx 5070ti")
    assert service.describe("42").startswith("Ta liste est vide")


def test_updating_a_watch_changes_its_price(service):
    service.add("42", "alice", "rtx 5070 ti", 750)
    service.add("42", "alice", "RTX 5070 Ti", 700)
    assert [w.max_price for w in service.store.for_owner("42")] == [700]


def test_unknown_models_are_refused(service):
    with pytest.raises(WatchError, match="modèle précis"):
        service.add("42", "alice", "carte graphique", 300)
    with pytest.raises(WatchError, match="positif"):
        service.add("42", "alice", "rtx 3070", 0)


def test_limits_per_user_and_global(service):
    service.add("42", "alice", "rtx 3070", 250)
    service.add("42", "alice", "rtx 3080", 350)
    with pytest.raises(WatchError, match="déjà 2 souhaits"):
        service.add("42", "alice", "rtx 4070", 400)
    service.add("7", "bob", "rtx 4070", 400)
    with pytest.raises(WatchError, match="déjà 3 modèles"):
        service.add("7", "bob", "rx 9070 xt", 500)
    service.add("7", "bob", "rtx 3070", 260)  # modèle déjà surveillé : accepté


def test_price_info(service):
    service.prices.record("vinted:1", service.resolve("rtx 3070"), 300)
    info = service.price_info("rtx 3070")
    assert "RTX 3070" in info and "1 annonces vues" in info


def test_market_overview(service):
    storage = service.prices.storage
    for i, (key, price) in enumerate([("gpu:rtx 3070", 300), ("gpu:rtx 3070", 280),
                                      ("gpu:rtx 3070", 260), ("ram:ddr4-16", 80)]):
        storage.record_price(f"vinted:{i}", key, price)
    text = service.market_overview()
    lines = text.splitlines()
    assert lines[1] == "• **rtx 3070** — 3 · 280 € · 260 €"
    assert "ddr4-16" in lines[2]
    assert "ddr4" not in service.market_overview("gpu")
    assert service.market_overview("psu").startswith("Pas encore")


def test_market_overview_fits_in_a_discord_message(service):
    storage = service.prices.storage
    for i in range(60):
        storage.record_price(f"vinted:{i}", f"gpu:modèle très long numéro {i:02d}", 100)
    assert len(service.market_overview(limit=60)) < 2000


def test_watch_searches_merge_users_on_same_model():
    watches = [Watch("1", "a", "rtx 3070", "gpu:rtx 3070", 250),
               Watch("2", "b", "RTX 3070", "gpu:rtx 3070", 300),
               Watch("2", "b", "b650", "motherboard:b650", 120)]
    searches = watch_searches(watches)
    assert [(s.query, s.max_price, s.priority) for s in searches] == [
        ("rtx 3070", 300, True), ("b650", 120, True)]


def test_notification_dedup(service):
    store = service.store
    assert store.last_notified_price("vinted:1", "42") is None
    store.mark_notified("vinted:1", "42", 200)
    assert store.last_notified_price("vinted:1", "42") == 200


@pytest.mark.parametrize("max_price", [750, 20])
def test_build_test_alert(storage, pricing_config, max_price):
    from pc_bot.analyzer import Analyzer
    from pc_bot.watches import build_test_alert

    analyzer = Analyzer(ComponentCatalog.load(), PriceEngine(storage), pricing_config)
    watch = Watch("42", "alice", "rtx 5070 ti", "gpu:rtx 5070 ti", max_price)
    alert = build_test_alert(analyzer, watch)
    assert alert.watch and alert.listing.title == "[TEST] RTX 5070 Ti"
    assert "message de test" in alert.warnings[0]
    assert build_test_alert(analyzer, None).listing.title.startswith("[TEST]")


def test_listing_uid_from_url():
    from pc_bot.watches import listing_uid_from_url

    assert listing_uid_from_url("https://www.vinted.fr/items/10611922390-samsung-ssd") \
        == "vinted:10611922390"
    lbc = "https://www.leboncoin.fr/ad/accessoires_informatique/3297661737"
    assert listing_uid_from_url(lbc) == "leboncoin:3297661737"
    assert listing_uid_from_url("https://example.com/x") is None


def test_ignore_from_url(service):
    from pc_bot.models import Listing

    storage = service.prices.storage
    item = Listing("vinted", "55", "RTX 5070 Ti", 639, "https://www.vinted.fr/items/55-rtx",
                   seller="scammeur")
    storage.save_listing(item, "gpu")
    storage.record_price(item.uid, "gpu:rtx 5070 ti", 639)
    message = service.ignore_from_url("https://www.vinted.fr/items/55-rtx-5070-ti")
    assert "scammeur" in message and "1 prix retiré" in message
    assert storage.is_ignored("vinted", "scammeur")
    # « RTX 5070 Ti » est un titre banal : le bloquer écarterait aussi les vendeurs honnêtes.
    assert not storage.is_ignored_title("vinted", "rtx 5070 TI")
    with pytest.raises(WatchError, match="jamais vu"):
        service.ignore_from_url("https://www.vinted.fr/items/999")
    with pytest.raises(WatchError, match="non reconnu"):
        service.ignore_from_url("pas un lien")


def test_ignore_keeps_generic_titles_of_other_sellers(service):
    """Cas réel du 09/11/2026 : « Carte graphique RTX 4070 Ti super » d'un arnaqueur."""
    from pc_bot.models import Listing

    storage = service.prices.storage
    scam = Listing("leboncoin", "3305337104", "Carte graphique RTX 4070 Ti super", 400,
                   "https://www.leboncoin.fr/ad/accessoires_informatique/3305337104",
                   seller="sac10")
    honest = Listing("leboncoin", "3301684410", "Carte Graphique RTX 4070 Ti super", 500,
                     "https://www.leboncoin.fr/ad/accessoires_informatique/3301684410",
                     seller="fluo54")
    for item in (scam, honest):
        storage.save_listing(item, "gpu")
        storage.record_price(item.uid, "gpu:rtx 4070 ti super", item.price)
    message = service.ignore_from_url(scam.url)
    assert "trop banal" in message and "1 prix retiré" in message
    assert storage.is_ignored("leboncoin", "sac10")
    assert not storage.is_ignored_title("leboncoin", honest.title)
    assert storage.conn.execute("SELECT uid FROM price_observations").fetchall() == [
        (honest.uid,)]


def test_ignore_blocks_distinctive_titles():
    from pc_bot.text import is_distinctive_title

    assert is_distinctive_title("Gainward Phantom GeForce RTX 4070 Ti Super 16 Go neuve")
    assert is_distinctive_title("MSI RTX 5070 Ti Gaming Trio OC 16Go neuve")
    assert not is_distinctive_title("Carte graphique RTX 4070 Ti super")
    assert not is_distinctive_title("RTX 3070 très bon état")
    assert not is_distinctive_title("Kit RAM DDR4 32 Go (2x16 Go) 3200 MHz neuf")
