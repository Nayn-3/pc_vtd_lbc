import pytest

from pc_bot.builds import Build, BuildError, BuildPlanner, load_builds, parse_parts
from pc_bot.catalog import ComponentCatalog
from pc_bot.inventory import Inventory
from pc_bot.models import Listing
from pc_bot.pricing import PriceEngine

BUILD = Build("AM4", ("ryzen 5 5600", "b550", "rtx 3070"), 600, {"boitier": 40})


@pytest.fixture
def planner(storage):
    catalog = ComponentCatalog.load({"gpu:rtx 3070": 250, "motherboard:b550": 70,
                                     "cpu:ryzen 5 5600": 75})
    inventory = Inventory(":memory:")
    yield BuildPlanner(catalog, PriceEngine(storage, min_samples=3), inventory)
    inventory.close()


def test_market_prices_and_margin(planner):
    plan = planner.plan(BUILD)
    assert [p.cost for p in plan.parts] == [75, 70, 250]
    assert plan.total_cost == 435 and plan.margin == 165
    text = planner.describe(plan)
    assert "Coût total : 435 €" in text and "+165 €" in text


def test_stock_parts_use_their_purchase_price(planner):
    planner.inventory.add("42", "RTX 3070 FE", 200, model_key="gpu:rtx 3070")
    plan = planner.plan(BUILD, "42")
    assert plan.total_cost == 385
    assert [p.component.key for p in plan.to_buy] == ["cpu:ryzen 5 5600", "motherboard:b550"]
    assert "Reste à acheter" in planner.describe(plan)
    # Le stock d'un autre membre n'est pas utilisé.
    assert planner.plan(BUILD, "7").total_cost == 435


def test_market_history_overrides_the_catalog(planner, storage):
    engine = planner.prices
    component = planner.component("rtx 3070")
    for i, price in enumerate([220, 230, 240]):
        storage.save_listing(Listing("vinted", str(i), "RTX 3070", price, "u"), "gpu")
        engine.record(f"vinted:{i}", component, price)
    assert planner.plan(BUILD).parts[2].cost == 230


def test_invalid_parts_and_config(planner):
    with pytest.raises(BuildError):
        planner.component("ventilateur rgb")
    assert "non reconnue" in planner.overview([Build("X", ("truc",))])
    assert "Aucune configuration" in planner.overview([])
    assert parse_parts("rtx 3070 ; b550, ") == ("rtx 3070", "b550")
    builds = load_builds([{"name": "A", "sale_price": 500, "parts": ["b550"],
                           "extras": {"boitier": 30}}])
    assert builds[0].extras == {"boitier": 30.0}
    assert planner.parts_index(builds + [Build("B", ("b550",))]) == {
        "motherboard:b550": ["A", "B"]}


def test_deal_alerts_mention_matching_builds(analyzer):
    analyzer.build_parts = {"gpu:rtx 3070": ["AM4"]}
    listing = Listing("vinted", "1", "RTX 3070 Gaming OC", 150, "u",
                      description="Testée fonctionnelle", description_checked=True)
    evaluation = analyzer.evaluate(listing)
    assert evaluation.is_deal
    assert "🧩 Utile pour ta config « AM4 »." in evaluation.reasons
