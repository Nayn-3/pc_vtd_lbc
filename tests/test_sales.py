import sqlite3
from datetime import UTC, datetime, timedelta

from pc_bot.models import Category, Component, Listing
from pc_bot.pricing import PriceEngine
from pc_bot.sources.leboncoin import availability_from_page as lbc_availability
from pc_bot.sources.vinted import availability_from_page as vinted_availability
from pc_bot.storage import Storage

GPU = Component(Category.GPU, "gpu:rtx 3070", "RTX 3070", 300)


def age(storage, uid, days):
    """Fait comme si l'annonce avait été vue pour la première fois il y a ``days`` jours."""
    when = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    storage.conn.execute("UPDATE listings SET first_seen = ? WHERE uid = ?", (when, uid))


def add(storage, uid, price, days_ago=2):
    listing = Listing("vinted", uid.split(":")[1], "RTX 3070", price, f"https://x/{uid}")
    storage.save_listing(listing, "gpu")
    storage.record_price(uid, GPU.key, price)
    age(storage, uid, days_ago)


def test_old_database_is_migrated(tmp_path):
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE listings (uid TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT"
                 " NOT NULL, price REAL NOT NULL, url TEXT NOT NULL, category TEXT, first_seen"
                 " TEXT NOT NULL, last_seen TEXT NOT NULL, notified_price REAL)")
    conn.execute("INSERT INTO listings VALUES ('vinted:1','vinted','t',1,'u',NULL,'a','a',NULL)")
    conn.commit()
    conn.close()
    storage = Storage(path)
    columns = {row[1] for row in storage.conn.execute("PRAGMA table_info(listings)")}
    assert {"gone_at", "gone_status", "last_checked", "notified_at", "published_at",
            "seller", "title_key"} <= columns
    assert storage.get_listing("vinted:1").price == 1
    # Le titre normalisé des anciennes annonces est rempli pour repérer les doublons.
    assert storage.conn.execute("SELECT title_key FROM listings").fetchone() == ("t",)


def test_listings_to_check_and_sales(storage):
    add(storage, "vinted:1", 250)
    add(storage, "vinted:2", 260)
    add(storage, "vinted:3", 270, days_ago=0)  # trop récente pour être revérifiée
    assert [uid for uid, _ in storage.listings_to_check("vinted", 10)] == ["vinted:1", "vinted:2"]
    storage.mark_checked("vinted:1", "sold")
    storage.mark_checked("vinted:2", "active")
    assert storage.listings_to_check("vinted", 10) == []  # vérifiée il y a moins de 24 h
    sales = storage.sales_since(GPU.key, datetime.now(UTC) - timedelta(days=30))
    assert [s.price for s in sales] == [250]
    assert 1.9 < sales[0].days_on_market < 2.1


def test_reference_uses_sales_once_enough(storage):
    engine = PriceEngine(storage, min_samples=1, min_sales=2)
    for i, price in enumerate([240, 260, 400, 420]):
        add(storage, f"vinted:{i}", price, days_ago=3 + i)
    assert engine.reference(GPU).from_sales is False
    storage.mark_checked("vinted:0", "sold")
    storage.mark_checked("vinted:2", "gone")  # supprimée (arnaque retirée ?) : pas une vente
    assert engine.reference(GPU).from_sales is False
    storage.mark_checked("vinted:1", "sold")
    reference = engine.reference(GPU)
    assert reference.from_sales and reference.value == 250
    assert "ventes constatées" in reference.source
    speed = engine.sell_speed(GPU.key)
    assert speed.sales == 2 and 3 <= speed.days <= 4


def vinted_page(item_id, can_buy, instant_buy, hidden=False, reserved=False):
    """Extrait de la structure réelle d'une page d'article (annonce vendue du 02/11/2026)."""
    import json

    def js(value):
        return "true" if value else "false"

    similar = '{"id":"999","can_buy":false,"instant_buy":false,"is_hidden":false}'
    item = (f'{{"business":false,"can_buy":{js(can_buy)},"id":"{item_id}",'
            f'"instant_buy":{js(instant_buy)},"is_hidden":{js(hidden)},'
            f'"is_reserved":{js(reserved)},"seller_id":"1"}}')
    chunk = json.dumps(f"5:[{similar},{item}]")
    return f"<script>self.__next_f.push([1,{chunk}])</script>"


def test_vinted_availability():
    url = "https://www.vinted.fr/items/12-rtx"
    assert vinted_availability("12", "https://www.vinted.fr/", "<html>") == "gone"
    assert vinted_availability("12", url, vinted_page("12", False, False)) == "sold"
    assert vinted_availability("12", url, vinted_page("12", True, True)) == "active"
    assert vinted_availability("12", url, vinted_page("12", False, False, reserved=True)) \
        == "active"
    assert vinted_availability("12", url, vinted_page("12", False, False, hidden=True)) == "gone"
    assert vinted_availability("12", url, "<html>") == "active"


def test_vinted_seller_reputation():
    import json

    from pc_bot.sources.vinted import seller_reputation

    chunk = json.dumps('{"feedback_count":109,"feedback_reputation":0.92}')
    page = f"<script>self.__next_f.push([1,{chunk}])</script>"
    assert seller_reputation(page) == (109, 0.92)
    assert seller_reputation("<html>") == (None, None)


def test_leboncoin_availability():
    import json

    def page(ad):
        data = {"props": {"pageProps": {"ad": ad}}} if ad is not None else {"props": {}}
        return f'<script id="__NEXT_DATA__">{json.dumps(data)}</script>'

    assert lbc_availability("7", page({"list_id": 7, "subject": "x", "status": "active"})) \
        == "active"
    assert lbc_availability("7", page({"list_id": 7, "subject": "x", "status": "sold"})) == "sold"
    assert lbc_availability("7", page({"list_id": 7, "subject": "x", "status": "deleted"})) \
        == "gone"
    assert lbc_availability("7", "<html>captcha</html>") is None


def lbc_page(page_route, ad, body=""):
    """Page Leboncoin réduite à sa structure (relevée sur de vraies pages le 24/11/2026)."""
    import json

    messages = {"transaction-status-sold": {"text": "Article vendu"},
                "transaction-status-purchase-in-progress":
                    {"text": "Un achat est en cours sur cet article"},
                "transaction-status-on-paused": {"text": "Annonce actuellement en pause"}}
    props = {"messages": messages}
    if page_route != "/":  # la page d'accueil n'a pas de clé « ad »
        props["ad"] = ad
    data = {"page": page_route, "props": {"pageProps": props}}
    return f'<body>{body}<script id="__NEXT_DATA__">{json.dumps(data)}</script></body>'


def test_leboncoin_transaction_banners():
    ad = {"list_id": 7, "subject": "GTX 1060 White 6 Go", "status": "active"}
    banner = '<p class="text-body-2 text-neutral">{}</p><h1>GTX 1060 White 6 Go</h1>'
    assert lbc_availability("7", lbc_page("/ad/[cat]/[id]", ad,
                                          banner.format("Article vendu"))) == "sold"
    # Achat en cours : souvent une arnaque qui sera annulée et remise en vente.
    assert lbc_availability("7", lbc_page("/ad/[cat]/[id]", ad, banner.format(
        "Un achat est en cours sur cet article"))) == "active"
    assert lbc_availability("7", lbc_page("/ad/[cat]/[id]", ad, banner.format(
        "Annonce actuellement en pause"))) == "active"
    # Sans bandeau, les mêmes phrases restent présentes dans les traductions : pas d'effet.
    assert lbc_availability("7", lbc_page("/ad/[cat]/[id]", ad)) == "active"


def test_leboncoin_missing_ad():
    # « Annonce introuvable » : route d'annonce, annonce vide.
    assert lbc_availability("7", lbc_page("/ad/[cat]/[id]", None)) == "gone"
    # Autre page (accueil après une redirection, page enregistrée en navigation) : inconnu.
    assert lbc_availability("7", lbc_page("/", None)) is None


def test_relisted_sale_counts_once(storage):
    """Arnaque « vendue », annulée puis remise en vente : une seule vente au plus."""
    title = "MSI Geforce RTX 3070 Gaming X Trio 8GB"
    for i in range(3):
        add_listing(storage, f"leboncoin:{i}", 150, title=title)
        gone_after(storage, f"leboncoin:{i}", 2, status="sold")
    add_listing(storage, "leboncoin:9", 300, seller="alice")
    gone_after(storage, "leboncoin:9", 3, status="sold")
    since = datetime.now(UTC) - timedelta(days=30)
    assert sorted(s.price for s in storage.sales_since(GPU.key, since)) == [150, 300]


# -- Prix nettoyés des arnaques et des republications --------------------------------------

def gone_after(storage, uid, days, status="gone"):
    """L'annonce est partie ``days`` jours après sa première apparition."""
    storage.mark_checked(uid, status)
    first = storage.conn.execute("SELECT first_seen FROM listings WHERE uid = ?",
                                 (uid,)).fetchone()[0]
    when = (datetime.fromisoformat(first) + timedelta(days=days)).isoformat()
    storage.conn.execute("UPDATE listings SET gone_at = ? WHERE uid = ?", (when, uid))


def add_listing(storage, uid, price, title="RTX 3070", seller=None, model=GPU.key, days_ago=8):
    source, item_id = uid.split(":")
    storage.save_listing(Listing(source, item_id, title, price, f"https://x/{uid}",
                                 seller=seller), "gpu", model)
    storage.record_price(uid, model, price)
    age(storage, uid, days_ago)


def prices(storage):
    return sorted(storage.prices_since(GPU.key, datetime.now(UTC) - timedelta(days=30)))


def test_quickly_removed_vinted_listings_do_not_count(storage):
    """Arnaques supprimées par Vinted en quelques jours : leur prix n'est pas le marché."""
    add_listing(storage, "vinted:1", 300)
    add_listing(storage, "vinted:2", 150)
    gone_after(storage, "vinted:2", 2)
    add_listing(storage, "vinted:3", 290)
    gone_after(storage, "vinted:3", 2, status="sold")  # vendue : compte
    add_listing(storage, "vinted:4", 280)
    gone_after(storage, "vinted:4", 20)  # retirée longtemps après : prix crédible
    # Leboncoin ne distingue pas vente et suppression : une disparition rapide compte.
    add_listing(storage, "leboncoin:5", 270)
    gone_after(storage, "leboncoin:5", 1)
    assert prices(storage) == [270, 280, 290, 300]


def test_reposts_count_once(storage):
    title = "MSI Geforce RTX 3070 Ventus 2x OC 8GB"
    for i in range(5):  # la même annonce republiée cinq fois
        add_listing(storage, f"leboncoin:{i}", 320, title=title)
    add_listing(storage, "leboncoin:10", 300, seller="bob")
    add_listing(storage, "leboncoin:11", 290, seller="bob")  # même vendeur, autre annonce
    # Titre banal : deux vendeurs différents peuvent l'écrire, chacun compte.
    add_listing(storage, "vinted:20", 280)
    add_listing(storage, "vinted:21", 280)
    # Le vendeur « bob » ne compte qu'une fois, à son prix le plus récent.
    assert prices(storage) == [280, 280, 290, 320]


def test_reference_ignores_outliers_and_implausible_sales(storage):
    engine = PriceEngine(storage, min_samples=3, min_sales=3)
    for i, price in enumerate([300, 310, 320, 330, 340, 900]):
        add_listing(storage, f"leboncoin:{i}", price, seller=f"s{i}")
    ref = engine.reference(GPU)
    assert ref.value == 320  # 900 € écarté (plus du double de la médiane)
    assert ref.samples == 5
    # Trois « ventes » à 100 € : bien trop sous les prix demandés pour être crédibles.
    for i in range(3):
        add_listing(storage, f"vinted:{i}", 100)
        gone_after(storage, f"vinted:{i}", 3, status="sold")
    assert engine.reference(GPU).value == 320
    assert not engine.reference(GPU).from_sales


def test_removed_twins(storage):
    """La même fausse annonce, remise en ligne après chaque suppression."""
    add_listing(storage, "vinted:1", 639, title="MSI RTX 3070 Gaming Trio")
    gone_after(storage, "vinted:1", 2)
    add_listing(storage, "vinted:2", 450)
    gone_after(storage, "vinted:2", 2)  # autre prix : sans rapport
    add_listing(storage, "vinted:3", 639, title="MSI RTX 3070 Gaming Trio OC")  # encore en ligne
    new = Listing("vinted", "9", "MSI Nvidia Geforce RTX 3070 Gaming Trio", 639, "https://x")
    assert storage.removed_twins(new, GPU.key) == 1
    assert storage.removed_twins(new, "gpu:rtx 3080") == 0
    lbc = Listing("leboncoin", "9", "MSI RTX 3070 Gaming Trio", 639, "https://x")
    assert storage.removed_twins(lbc, GPU.key) == 0


def test_model_key_is_backfilled_for_old_listings(tmp_path):
    path = tmp_path / "db.sqlite"
    storage = Storage(path)
    storage.save_listing(Listing("vinted", "1", "RTX 3070", 300, "https://x"), "gpu")
    storage.record_price("vinted:1", GPU.key, 300)
    storage.conn.execute("UPDATE listings SET model_key = NULL")
    storage.conn.commit()
    storage.close()
    storage = Storage(path)
    assert storage.conn.execute("SELECT model_key FROM listings").fetchone()[0] == GPU.key
    storage.close()
