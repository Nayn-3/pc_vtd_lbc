import pytest

from pc_bot.analyzer import Analyzer
from pc_bot.catalog import ComponentCatalog
from pc_bot.config import load_default_config
from pc_bot.pricing import PriceEngine
from pc_bot.storage import Storage


@pytest.fixture
def storage():
    store = Storage(":memory:")
    yield store
    store.close()


@pytest.fixture
def pricing_config():
    return load_default_config()["pricing"]


@pytest.fixture
def analyzer(storage, pricing_config):
    engine = PriceEngine(storage, history_days=30, min_samples=3)
    # Prix figés pour que les tests ne dépendent pas des recalibrages du catalogue.
    overrides = {"gpu:rtx 3070": 250, "motherboard:b550": 70, "cpu:ryzen 5 5600": 75,
                 "cpu:ryzen 7 5800x3d": 200}
    return Analyzer(ComponentCatalog.load(overrides), engine, pricing_config)
