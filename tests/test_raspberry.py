import pytest

from pc_bot.catalog import ComponentCatalog
from pc_bot.models import Category, Listing
from pc_bot.pricing import PriceEngine
from pc_bot.watches import Watch, WatchService, WatchStore, watch_matches


@pytest.mark.parametrize("title, key", [
    ("Raspberry Pi 5 8Go", "sbc:raspberry pi 5 8gb"),
    ("Raspberry pi 4 model B 4GB + boitier + alim", "sbc:raspberry pi 4 4gb"),
    ("RPi5 16 Go", "sbc:raspberry pi 5 16gb"),
    ("raspberry pi 4b 2gb", "sbc:raspberry pi 4 2gb"),
    ("Raspberry Pi 5 (8 Go) + NVMe Base + SSD 256Go", "sbc:raspberry pi 5 8gb"),
    ("Raspberry pi 5 avec carte SD 64go", "sbc:raspberry pi 5"),
])
def test_raspberry_models(title, key):
    result = ComponentCatalog.load().classify(title)
    assert result.category is Category.SBC
    assert result.components[0].key == key


@pytest.mark.parametrize("title", ["Boîtier pour Raspberry Pi 5", "Raspberry Pi 400",
                                   "Alimentation officielle Raspberry Pi 5 27W",
                                   "Raspberry Pi 3 B+", "Raspberry Pi Pico W",
                                   "Écran tactile raspberry pi 4"])
def test_raspberry_accessories_and_other_models_are_ignored(title):
    assert ComponentCatalog.load().classify(title).category is None


def test_watch_without_memory_covers_all_variants():
    assert watch_matches("sbc:raspberry pi 5", "sbc:raspberry pi 5 8gb")
    assert watch_matches("gpu:rtx 3060", "gpu:rtx 3060 12gb")
    assert not watch_matches("gpu:rtx 3060", "gpu:rtx 3060 ti")
    assert not watch_matches("sbc:raspberry pi 5 8gb", "sbc:raspberry pi 5 4gb")


def test_raspberry_is_watch_only(analyzer):
    listing = Listing("vinted", "1", "Raspberry Pi 5 8Go", 40, "u",
                      description="Fonctionne parfaitement")
    evaluation = analyzer.evaluate(listing)
    assert not evaluation.is_deal and evaluation.watchable
    assert "listes de souhaits" in evaluation.rejection
    alert = analyzer.for_watch(evaluation, 60)
    assert alert.is_deal and alert.watch


def test_raspberry_wish(storage):
    store = WatchStore(":memory:")
    service = WatchService(store, ComponentCatalog.load(), PriceEngine(storage))
    assert "Raspberry Pi 5" in service.add("42", "alice", "raspberry pi 5", 70)
    assert store.for_owner("42") == [Watch("42", "alice", "raspberry pi 5",
                                           "sbc:raspberry pi 5", 70)]
    store.close()
