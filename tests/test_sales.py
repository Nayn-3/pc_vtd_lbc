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
    assert lbc_availability("7", page(None)) == "gone"
    assert lbc_availability("7", "<html>captcha</html>") is None
