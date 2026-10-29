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
    return Analyzer(ComponentCatalog.load(), engine, pricing_config)
