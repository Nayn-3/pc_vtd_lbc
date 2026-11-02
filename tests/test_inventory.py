import pytest

from pc_bot.catalog import ComponentCatalog
from pc_bot.inventory import Inventory, InventoryError, InventoryService
from pc_bot.models import Listing
from pc_bot.pricing import PriceEngine


@pytest.fixture
def service(storage):
    inventory = Inventory(":memory:")
    yield InventoryService(inventory, ComponentCatalog.load(), PriceEngine(storage, min_samples=1))
    inventory.close()


def test_buy_from_alert_then_sell(service, storage):
    storage.save_listing(Listing("vinted", "123", "RTX 3070 Founders Edition", 230, "u"), "gpu")
    message = service.add_from_listing("42", "vinted:123", 245)
    assert "RTX 3070" in message and "245 €" in message
    item = service.inventory.in_stock("42")[0]
    assert (item.category, item.model_key) == ("gpu", "gpu:rtx 3070")
    assert "RTX 3070" in service.describe_stock("42")
    with pytest.raises(InventoryError, match="déjà"):
        service.add_from_listing("42", "vinted:123", 245)

    assert "+55 €" in service.sell("42", item.id, 300)
    assert service.inventory.in_stock("42") == []
    report = service.report("42")
    assert "Ventes : 1 article(s) pour 300 €" in report and "+55 €" in report
    with pytest.raises(InventoryError):
        service.sell("42", item.id, 300)


def test_stock_is_per_user_and_validated(service):
    with pytest.raises(InventoryError, match="inconnue"):
        service.add_from_listing("42", "vinted:999", 100)
    with pytest.raises(InventoryError, match="positif"):
        service.add_manual("42", "Ryzen 5 5600", 0)
    service.add_manual("42", "Ryzen 5 5600", 70)
    assert service.describe_stock("7").startswith("Ton stock est vide")
    item = service.inventory.in_stock("42")[0]
    with pytest.raises(InventoryError):
        service.remove("7", item.id)
    assert "retiré" in service.remove("42", item.id)
    assert service.inventory.in_stock("42") == []


def test_loss_is_reported(service):
    service.add_manual("42", "B550 Tomahawk", 90)
    item = service.inventory.in_stock("42")[0]
    assert "−10 €" in service.sell("42", item.id, 80)


def test_feedback_is_recorded(service):
    service.inventory.record_feedback("vinted:1", "42", "skip")
    service.inventory.record_feedback("vinted:1", "42", "skip")
    rows = service.inventory.conn.execute("SELECT verdict FROM feedback").fetchall()
    assert rows == [("skip",)]
