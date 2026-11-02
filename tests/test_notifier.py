from datetime import UTC, datetime

from pc_bot.models import Category, Listing
from pc_bot.notifier import DiscordNotifier, build_embed


class Response:
    def __init__(self, status=204, payload=None):
        self.status_code = status
        self.payload = payload
        self.text = ""

    def json(self):
        return self.payload


def deal(analyzer, title="MSI RTX 3070 Gaming X", price=180, **kwargs):
    listing = Listing("vinted", "1", title, price, "https://www.vinted.fr/items/1",
                      "Fonctionne parfaitement", image_url="https://img/1.jpg",
                      published_at=datetime(2026, 10, 29, 14, tzinfo=UTC), **kwargs)
    evaluation = analyzer.evaluate(listing)
    assert evaluation.is_deal, evaluation.rejection
    return evaluation


def test_embed_is_a_readable_card(analyzer):
    embed = build_embed(deal(analyzer, buyer_total=189.7, condition="Très bon état"))
    assert embed["title"] == "🎮 RTX 3070 — 180 €"
    assert embed["url"] == "https://www.vinted.fr/items/1"
    assert embed["image"]["url"] == "https://img/1.jpg"
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert "frais et port compris" in fields["💶 Prix"]
    assert fields["📊 Référence"] == "250 €"
    assert fields["📉 Remise"] == "-28 %"
    # 250 € x 0,9 (revente) - (189,70 € frais Vinted compris + 7 € de port) = 28 €
    assert fields["💰 Marge nette"] == "~28 €"
    assert "Très bon état" in fields["🔧 État"]
    assert "sous la référence" in fields["✅ Pourquoi c'est intéressant"]
    assert "⚠️ Points de vigilance" in fields
    assert embed["timestamp"].startswith("2026-10-29T14:00")
    assert all(len(v) <= 1024 for v in fields.values())


def test_kit_embed_lists_platform(analyzer):
    embed = build_embed(deal(analyzer, "Kit Ryzen 5 7600 + B650 + 32Go DDR5", 280))
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert fields["🖥️ Plateforme"] == "AM5"
    assert embed["title"].startswith("📦")


def test_routing_and_rate_limit(analyzer):
    calls, sleeps = [], []
    responses = [Response(429, {"retry_after": 1.5}), Response(204)]

    def post(url, json, timeout):
        calls.append((url, json))
        return responses.pop(0)

    notifier = DiscordNotifier({"gpu": "https://hook/gpu", "default": "https://hook/def"},
                               post=post, sleep=sleeps.append)
    assert notifier.notify(deal(analyzer))
    assert [c[0] for c in calls] == ["https://hook/gpu"] * 2
    assert sleeps == [2.0]
    assert notifier.webhook_for(Category.RAM) == "https://hook/def"


def test_missing_webhook_is_reported(analyzer):
    assert not DiscordNotifier({}, post=lambda *a, **k: Response()).notify(deal(analyzer))


def test_watch_alerts_use_their_own_channel(analyzer):
    calls = []
    evaluation = deal(analyzer)
    evaluation.watch = True
    notifier = DiscordNotifier({"gpu": "https://hook/gpu", "watch": "https://hook/watch"},
                               post=lambda url, json, timeout: calls.append((url, json))
                               or Response(204))
    assert notifier.notify(evaluation)
    url, payload = calls[0]
    assert url == "https://hook/watch"
    assert payload["embeds"][0]["title"].startswith("⭐ 🎮")


CHANNELS = {"gpu": "gpu", "cpu": "cpu", "motherboard": "carte-mere", "kit": "kits",
            "default": "bot-status"}


def test_alerts_go_to_category_channel_through_the_bot(analyzer):
    sent = []
    notifier = DiscordNotifier({"gpu": "https://hook/gpu"}, channels=CHANNELS,
                               post=lambda *a, **k: Response(204))
    notifier.channel_sender = lambda channel, embed, content, uid: sent.append(
        (channel, embed, content)) or True
    assert notifier.notify(deal(analyzer))
    assert notifier.status("✅ démarré")
    assert [(c, bool(e), t) for c, e, t in sent] == [("gpu", True, None),
                                                     ("bot-status", False, "✅ démarré")]


def test_routes_take_precedence(analyzer):
    from pc_bot.notifier import channel_for

    routes = [{"model": "gpu:rtx 50", "channel": "rtx-50"},
              {"platform": "AM5", "category": "kit", "channel": "kits-am5"}]
    rtx50 = deal(analyzer, "RTX 5070 Ti Gaming", 480)
    rtx30 = deal(analyzer)
    kit = deal(analyzer, "Kit Ryzen 5 7600 + B650 + 32Go DDR5", 280)
    assert channel_for(rtx50, CHANNELS, routes) == "rtx-50"
    assert channel_for(rtx30, CHANNELS, routes) == "gpu"
    assert channel_for(kit, CHANNELS, routes) == "kits-am5"
    assert channel_for(kit, CHANNELS, []) == "kits"


def test_webhook_is_the_fallback_when_the_bot_fails(analyzer):
    calls = []
    notifier = DiscordNotifier({"gpu": "https://hook/gpu"}, channels=CHANNELS,
                               post=lambda url, json, timeout: calls.append(url)
                               or Response(204))
    notifier.channel_sender = lambda channel, embed, content, uid: False
    assert notifier.notify(deal(analyzer))
    assert calls == ["https://hook/gpu"]
