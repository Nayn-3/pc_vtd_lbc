from datetime import UTC, datetime, timedelta

from pc_bot.models import Category, Component, Listing
from pc_bot.pricing import PriceEngine

GPU = Component(Category.GPU, "gpu:rtx 3070", "RTX 3070", 250)
CPU = Component(Category.CPU, "cpu:ryzen 5 5600", "Ryzen 5 5600", 75, "AM4")


def test_catalog_reference_until_enough_samples(storage):
    engine = PriceEngine(storage, min_samples=3)
    engine.record("a", GPU, 200)
    ref = engine.reference(GPU)
    assert ref.value == 250
    assert ref.source == "estimation du catalogue"
    assert ref.samples == 1


def test_median_of_history(storage):
    engine = PriceEngine(storage, min_samples=3)
    for uid, price in [("a", 200), ("b", 220), ("c", 240), ("d", 300)]:
        engine.record(uid, GPU, price)
    ref = engine.reference(GPU)
    assert ref.value == 230
    assert ref.samples == 4
    assert "médiane" in ref.source


def test_outliers_and_old_prices_are_ignored(storage):
    engine = PriceEngine(storage, history_days=30, min_samples=1)
    assert not engine.record("box", GPU, 20)
    assert not engine.record("joke", GPU, 9999)
    storage.record_price("old", GPU.key, 400, datetime.now(UTC) - timedelta(days=60))
    engine.record("new", GPU, 210)
    assert engine.reference(GPU).value == 210


def test_same_listing_counts_once(storage):
    engine = PriceEngine(storage, min_samples=1)
    engine.record("a", GPU, 260)
    engine.record("a", GPU, 240)
    assert storage.prices_since(GPU.key, datetime.now(UTC) - timedelta(days=1)) == [240]


def test_kit_reference_sums_components(storage):
    engine = PriceEngine(storage, min_samples=1)
    engine.record("a", CPU, 70)
    ref = engine.kit_reference([GPU, CPU])
    assert ref.value == 320
    assert "1/2" in ref.source


def test_listing_tracking(storage):
    listing = Listing("vinted", "42", "RTX 3070", 230, "https://x")
    assert storage.get_listing(listing.uid) is None
    storage.save_listing(listing, "gpu")
    storage.mark_notified(listing.uid, 230)
    listing.price = 200
    storage.save_listing(listing, "gpu")
    stored = storage.get_listing(listing.uid)
    assert stored.price == 200
    assert stored.notified_price == 230


def test_to_float_handles_french_prices():
    from pc_bot.sources.base import to_float

    assert to_float("1 234,50 €") == 1234.5
    assert to_float({"amount": "180.0"}) == 180
    assert to_float([140]) == 140
    assert to_float("gratuit") is None
