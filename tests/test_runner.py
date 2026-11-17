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
    raw["general"]["health"] = {"alert_after_minutes": 30, "daily_report_hour": None}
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



def test_weighted_rotation_runs_heavy_searches_more_often(make_bot):
    from collections import Counter

    source = FakeSource([])
    source.config = {"searches_per_cycle": 2, "searches": [
        {"query": "ddr4", "weight": 3}, {"query": "ryzen", "weight": 3},
        "ssd", {"query": "boitier", "weight": 0.5}]}
    bot, _ = make_bot(source)
    rounds = [[s.query for s in bot.searches_this_cycle(source)] for _ in range(30)]
    assert all(len(set(r)) == 2 for r in rounds)  # jamais deux fois la même par tournée
    counts = Counter(q for r in rounds for q in r)
    # Poids 3 / 3 / 1 / 0,5 sur 60 passages : 24, 24, 8, 4.
    assert counts == {"ddr4": 24, "ryzen": 24, "ssd": 8, "boitier": 4}
    # Une recherche de poids 3 n'attend jamais plus de 2 tournées.
    gaps = [i for i, r in enumerate(rounds) if "ddr4" in r]
    assert max(b - a for a, b in zip(gaps, gaps[1:], strict=False)) <= 2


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


def make_watch(owner="42", query="rtx 3070", max_price=200.0, name="alice"):
    from pc_bot.watches import Watch

    return Watch(owner, name, query, "gpu:" + query, max_price)


def test_watch_searches_are_prioritised_and_capped(make_bot):
    from pc_bot.watches import Watch

    source = FakeSource([])
    source.config = {"searches_per_cycle": 1, "max_priority_searches": 1,
                     "searches": ["a", "b"]}
    bot, _ = make_bot(source)
    bot.config_watches = [make_watch(query="rtx 5070 ti", max_price=750),
                          Watch("7", "bob", "rx 9070 xt", "gpu:rx 9070 xt", 600)]
    rounds = [[s.query for s in bot.searches_this_cycle(source)] for _ in range(3)]
    # 1 recherche prioritaire maximum : le second souhait passe en rotation.
    assert rounds == [["rtx 5070 ti", "rx 9070 xt"], ["rtx 5070 ti", "a"], ["rtx 5070 ti", "b"]]


def test_personal_alert_sent_to_each_matching_user(make_bot, storage):
    from pc_bot.watches import WatchStore

    store = WatchStore(":memory:")
    store.add(make_watch(owner="42", max_price=200, name="alice"))
    store.add(make_watch(owner="7", max_price=150, name="bob"))
    sent = []
    source = FakeSource([[listing("1", "RTX 3070", 190)], [listing("1", "RTX 3070", 185)]])
    bot, notifier = make_bot(source)
    bot.watch_store = store
    bot.messenger = lambda owner, alert: sent.append((owner, alert)) or True
    stats = bot.run_cycle()
    bot.run_cycle()  # légère baisse : pas de nouvelle alerte
    assert [owner for owner, _ in sent] == ["42"]  # bob a un budget de 150 €
    assert sent[0][1].watch and sent[0][1].reasons[0].startswith("⭐")
    assert stats.outcomes["alertes perso"] == 1
    assert len(notifier.sent) == 1  # l'alerte revente publique part aussi (190 € < référence)


def test_config_watch_uses_webhook(make_bot):
    source = FakeSource([[listing("1", "RTX 3070", 240)]])
    bot, notifier = make_bot(source)
    bot.config_watches = [make_watch(owner="config", max_price=250)]
    bot.run_cycle()
    assert [alert.watch for alert in notifier.sent] == [True]


def test_config_watches_resolve_models(settings):
    from pc_bot.catalog import ComponentCatalog
    from pc_bot.config import WatchItem
    from pc_bot.runner import config_watches

    settings.watchlist = [WatchItem("rtx 5070 ti", 750), WatchItem("carte graphique", 300)]
    watches = config_watches(ComponentCatalog.load(), settings)
    assert [(w.owner, w.model_key, w.max_price) for w in watches] == [
        ("config", "gpu:rtx 5070 ti", 750)]


def test_cycle_checks_tracked_listings_for_sales(make_bot, storage):
    from datetime import UTC, datetime, timedelta

    class CheckingSource(FakeSource):
        config = {"availability_checks_per_cycle": 2}

        def check_availability(self, listing_id, url):
            return {"1": "sold", "2": "active"}[listing_id]

    for uid in ("1", "2"):
        storage.save_listing(listing(uid, "RTX 3070", 240), "gpu")
        storage.record_price(f"vinted:{uid}", "gpu:rtx 3070", 240)
    old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    storage.conn.execute("UPDATE listings SET first_seen = ?", (old,))
    bot, _ = make_bot(CheckingSource([]))
    stats = bot.run_cycle()
    assert stats.outcomes["ventes détectées"] == 1
    row = storage.conn.execute("SELECT gone_status FROM listings WHERE uid='vinted:1'").fetchone()
    assert row == ("sold",)


def test_fast_lane_runs_watch_searches_during_pause(make_bot, settings):
    from pc_bot.watches import Watch

    settings.general["watch_fast_lane"] = {"interval_seconds": 90, "jitter_seconds": 0,
                                           "max_searches_per_tick": 1}
    settings.general["quiet_hours"] = None

    class Recorder(FakeSource):
        def __init__(self, name, every):
            super().__init__([])
            self.name = name
            self.config = {"fast_lane_every": every}
            self.queries = []

        def search(self, search):
            self.queries.append(search.query)
            return []

    vinted, lbc = Recorder("vinted", 1), Recorder("leboncoin", 2)
    slept = []
    bot, _ = make_bot(vinted)
    bot.sources = [vinted, lbc]
    bot.sleep = slept.append
    bot.config_watches = [Watch("config", "c", "rtx 5070 ti", "gpu:rtx 5070 ti", 750),
                          Watch("config", "c", "rx 9070 xt", "gpu:rx 9070 xt", 600)]
    bot.wait_with_fast_lane(300)
    # 3 passes de 90 s dans 300 s, une recherche par passe, à tour de rôle.
    assert vinted.queries == ["rtx 5070 ti", "rx 9070 xt", "rtx 5070 ti"]
    assert lbc.queries == ["rx 9070 xt"]  # une passe sur deux
    assert sum(slept) == 300


def test_fast_lane_disabled_without_watches(make_bot, settings):
    settings.general["watch_fast_lane"] = {"interval_seconds": 90}
    slept = []
    bot, _ = make_bot(FakeSource([]))
    bot.sleep = slept.append
    bot.wait_with_fast_lane(300)
    assert slept == [300]


def scam(uid, seller="scammeur", price=639):
    item = listing(uid, "MSI RTX 5070 Ti Gaming Trio OC 16Go neuve", price)
    item.seller = seller
    return item


def test_reposted_scam_is_alerted_once_and_recorded_once(make_bot, storage):
    """Annonce à 639 € republiée plusieurs fois par jour (cas réel du 01/11/2026)."""
    from pc_bot.watches import Watch

    sent = []
    source = FakeSource([[scam("1")], [scam("2")], [scam("3", price=645)]])
    bot, _ = make_bot(source)
    bot.config_watches = [Watch("42", "moi", "rtx 5070 ti", "gpu:rtx 5070 ti", 750)]
    bot.messenger = lambda owner, alert: sent.append(alert) or True
    for _ in range(3):
        bot.run_cycle()
    assert len(sent) == 1
    rows = storage.conn.execute("SELECT COUNT(*) FROM price_observations").fetchone()
    assert rows == (1,)  # la médiane n'est pas tirée vers le bas par les doublons


def test_ignored_seller_is_skipped(make_bot, storage):
    storage.save_listing(scam("1"), "gpu")
    storage.record_price("vinted:1", "gpu:rtx 5070 ti", 639)
    assert storage.ignore_seller("vinted", "scammeur") == 1  # prix retiré de l'historique
    bot, _ = make_bot(FakeSource([]))
    assert bot.process(FakeSource([]), scam("9")) is None


def test_scam_reposted_from_new_accounts_is_alerted_once(make_bot, storage):
    """L'arnaqueur crée un nouveau compte à chaque republication."""
    from pc_bot.watches import Watch

    sent = []
    source = FakeSource([[scam("1", seller="compte1")], [scam("2", seller="compte2")],
                         [scam("3", seller="compte3")]])
    bot, _ = make_bot(source)
    bot.config_watches = [Watch("42", "moi", "rtx 5070 ti", "gpu:rtx 5070 ti", 750)]
    bot.messenger = lambda owner, alert: sent.append(alert) or True
    for _ in range(3):
        bot.run_cycle()
    assert len(sent) == 1


def test_short_common_titles_from_different_sellers_are_kept(make_bot, storage):
    first, second = listing("1", "RTX 3070", 240), listing("2", "RTX 3070", 240)
    first.seller, second.seller = "alice", "bob"
    bot, _ = make_bot(FakeSource([]))
    bot.process(FakeSource([]), first)
    assert bot.process(FakeSource([]), second) is not None


def test_generic_title_from_another_seller_is_not_a_repost(make_bot):
    first = listing("1", "Carte graphique RTX 3070 très bon état", 200)
    second = listing("2", "Carte graphique RTX 3070 très bon état", 200)
    first.seller, second.seller = "alice", "bob"
    bot, _ = make_bot(FakeSource([]))
    bot.process(FakeSource([]), first)
    assert bot.process(FakeSource([]), second) is not None


def test_ignored_title_blocks_new_accounts(make_bot, storage):
    storage.ignore_title("vinted", "MSI RTX 5070 Ti Gaming Trio OC 16Go neuve")
    bot, _ = make_bot(FakeSource([]))
    assert bot.process(FakeSource([]), scam("77", seller="nouveau_compte")) is None
