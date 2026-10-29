from datetime import UTC, datetime, timedelta

import pytest

from pc_bot.config import Search, Settings, load_default_config
from pc_bot.http import BlockedError, HTTPStatusError
from pc_bot.models import Listing
from pc_bot.runner import Bot


class FakeSource:
    name = "vinted"
    config: dict = {}

    def __init__(self, batches, description="Fonctionne parfaitement"):
        self.batches = batches
        self.description = description
        self.enriched = []

    def search(self, search):
        batch = self.batches.pop(0) if self.batches else []
        if isinstance(batch, Exception):
            raise batch
        return batch

    def enrich(self, listing):
        self.enriched.append(listing.uid)
        listing.description = self.description
        listing.description_checked = True


class FakeNotifier:
    def __init__(self):
        self.sent = []
        self.statuses = []

    def notify(self, evaluation):
        self.sent.append(evaluation)
        return True

    def status(self, message):
        self.statuses.append(message)
        return True


def listing(uid, title, price, hours_ago=1, checked=True):
    return Listing("vinted", uid, title, price, f"https://x/{uid}",
                   "Fonctionne parfaitement" if checked else "",
                   published_at=datetime.now(UTC) - timedelta(hours=hours_ago),
                   description_checked=checked)


@pytest.fixture
def settings():
    raw = load_default_config()
    return Settings(raw["general"], raw["pricing"], raw["http"], raw["sources"],
                    [Search("rtx")], {})


@pytest.fixture
def make_bot(settings, analyzer, storage):
    def factory(source, now=None):
        notifier = FakeNotifier()
        bot = Bot(settings, [source], analyzer, storage, notifier, sleep=lambda s: None,
                  now=now or datetime.now)
        return bot, notifier
    return factory


def test_deal_is_notified_once(make_bot):
    deal = listing("1", "RTX 3070", 180)
    source = FakeSource([[deal], [deal]])
    bot, notifier = make_bot(source)
    assert bot.run_cycle().deals == 1
    bot.run_cycle()
    assert len(notifier.sent) == 1


def test_non_deals_and_old_listings_are_not_notified(make_bot):
    source = FakeSource([[listing("1", "RTX 3070", 245), listing("2", "RTX 3080", 200, 48)]])
    bot, notifier = make_bot(source)
    stats = bot.run_cycle()
    assert notifier.sent == []
    assert stats.deals == 1
    assert stats.outcomes == {"trop anciennes": 1}
    assert "1 trop anciennes" in stats.summary()


def test_old_listing_with_price_drop_is_notified(make_bot):
    source = FakeSource([[listing("1", "RTX 3070", 260, hours_ago=72)],
                         [listing("1", "RTX 3070", 180, hours_ago=72)]])
    bot, notifier = make_bot(source)
    bot.run_cycle()
    stats = bot.run_cycle()
    assert stats.outcomes == {"envoyées": 1}
    assert notifier.sent[0].reasons[0] == "Baisse de prix : 260 € → 180 €."


def test_failed_discord_send_is_reported(make_bot):
    class BrokenNotifier(FakeNotifier):
        def notify(self, evaluation):
            return False

    source = FakeSource([[listing("1", "RTX 3070", 180)], [listing("1", "RTX 3070", 180)]])
    bot, _ = make_bot(source)
    bot.notifier = BrokenNotifier()
    assert bot.run_cycle().outcomes == {"échecs d'envoi": 1}


def test_price_drop_is_notified_again(make_bot):
    source = FakeSource([[listing("1", "RTX 3070", 190)], [listing("1", "RTX 3070", 185)],
                         [listing("1", "RTX 3070", 160)]])
    bot, notifier = make_bot(source)
    for _ in range(3):
        bot.run_cycle()
    assert [e.listing.price for e in notifier.sent] == [190, 160]
    assert notifier.sent[1].reasons[0].startswith("Baisse de prix")


def test_description_is_checked_before_notifying(make_bot):
    source = FakeSource([[listing("1", "RTX 3070", 180, checked=False)]],
                        description="Artefacts en jeu")
    bot, notifier = make_bot(source)
    bot.run_cycle()
    assert source.enriched == ["vinted:1"]
    assert notifier.sent == []


def test_blocked_source_is_reported_once(make_bot):
    source = FakeSource([BlockedError("vinted bloqué"), BlockedError("vinted bloqué")])
    bot, notifier = make_bot(source)
    bot.run_cycle()
    bot.run_cycle()
    assert len(notifier.statuses) == 1


def test_errors_do_not_stop_the_cycle(make_bot):
    source = FakeSource([RuntimeError("boom")])
    bot, _ = make_bot(source)
    assert bot.run_cycle().errors == 1


def test_repeated_http_errors_skip_the_source(make_bot, settings):
    settings.searches = [Search(f"q{i}") for i in range(10)]
    source = FakeSource([HTTPStatusError(404, "https://x")] * 10)
    bot, _ = make_bot(source)
    assert bot.run_cycle().errors == 3


def test_slow_source_runs_every_n_cycles(make_bot):
    source = FakeSource([[], [], [], []])
    source.config = {"every_n_cycles": 3, "searches": [{"query": "b550"}, "ddr4"]}
    calls = []
    original = source.search
    source.search = lambda search: calls.append(search.query) or original(search)
    bot, _ = make_bot(source)
    for _ in range(4):
        bot.run_cycle()
    assert sorted(calls) == ["b550", "b550", "ddr4", "ddr4"]  # tournées 1 et 4


def test_priority_searches_run_every_cycle_and_others_rotate(make_bot):
    source = FakeSource([])
    source.config = {"searches_per_cycle": 2, "searches": [
        {"query": "rtx", "priority": True}, "a", "b", "c"]}
    bot, _ = make_bot(source)
    rounds = [[s.query for s in bot.searches_this_cycle(source)] for _ in range(3)]
    assert rounds == [["rtx", "a", "b"], ["rtx", "c", "a"], ["rtx", "b", "c"]]


@pytest.mark.parametrize(("hour", "asleep"), [(1, False), (2, True), (6, True), (7, False)])
def test_quiet_hours(make_bot, hour, asleep):
    bot, _ = make_bot(FakeSource([]), now=lambda: datetime(2026, 10, 29, hour, 30))
    assert (bot.seconds_until_awake() > 0) is asleep


def test_removed_vinted_item_is_not_notified(make_bot):
    class RemovedSource(FakeSource):
        def enrich(self, listing):
            listing.unavailable = True

    source = RemovedSource([[listing("1", "RTX 3070", 180, checked=False)]])
    bot, notifier = make_bot(source)
    bot.run_cycle()
    assert notifier.sent == []


def test_watchlist_adds_priority_searches(make_bot, settings):
    from pc_bot.config import WatchItem

    settings.watchlist = [WatchItem("rtx 5070 ti", 750)]
    source = FakeSource([])
    source.config = {"searches_per_cycle": 1, "searches": ["a", "b"]}
    bot, _ = make_bot(source)
    queries = [s.query for s in bot.searches_this_cycle(source)]
    assert queries == ["rtx 5070 ti", "a"]


def test_watchlist_keys_resolve_models(settings):
    from pc_bot.catalog import ComponentCatalog
    from pc_bot.config import WatchItem
    from pc_bot.runner import watchlist_keys

    settings.watchlist = [WatchItem("rtx 5070 ti", 750), WatchItem("carte graphique", 300)]
    assert watchlist_keys(ComponentCatalog.load(), settings) == {"gpu:rtx 5070 ti": 750}
