from pc_bot.config import deep_merge, load_settings, read_webhooks
from pc_bot.models import Category


def test_deep_merge_keeps_unrelated_keys():
    base = {"a": {"x": 1, "y": 2}, "b": 3}
    merged = deep_merge(base, {"a": {"y": 20}})
    assert merged == {"a": {"x": 1, "y": 20}, "b": 3}
    assert base["a"]["y"] == 2


def test_load_settings_merges_user_file(tmp_path, monkeypatch):
    monkeypatch.delenv("PC_BOT_PROXY", raising=False)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "pricing:\n  deal_threshold: 0.3\nsearches:\n  - {query: rtx 3070, max_price: 300}\n"
        "  - ryzen\n",
        encoding="utf-8",
    )
    settings = load_settings(cfg, env_file=None)
    assert settings.pricing["deal_threshold"] == 0.3
    assert settings.pricing["min_samples"] == 5
    assert [s.query for s in settings.searches] == ["rtx 3070", "ryzen"]
    assert settings.searches[0].max_price == 300
    assert settings.max_price(Category.GPU) == 1200


def test_webhooks_fallback_to_default():
    hooks = read_webhooks({"DISCORD_WEBHOOK_GPU": "https://g", "DISCORD_WEBHOOK_DEFAULT": "https://d"})
    assert hooks == {"gpu": "https://g", "default": "https://d"}


def test_case_and_aio_webhooks():
    hooks = read_webhooks({"DISCORD_WEBHOOK_CASE": "https://c", "DISCORD_WEBHOOK_AIO": "https://a"})
    assert hooks == {"case": "https://c", "cooling": "https://a"}
    # Le nom de la catégorie reste accepté, et prime sur l'alias.
    hooks = read_webhooks({"DISCORD_WEBHOOK_COOLING": "https://x", "DISCORD_WEBHOOK_AIO": "https://a"})
    assert hooks == {"cooling": "https://x"}


def test_watchlist_is_parsed(tmp_path, monkeypatch):
    monkeypatch.delenv("PC_BOT_PROXY", raising=False)
    cfg = tmp_path / "config.yaml"
    cfg.write_text("watchlist:\n  - {query: rtx 5070 ti, max_price: 750}\n", encoding="utf-8")
    settings = load_settings(cfg, env_file=None)
    assert [(w.query, w.max_price) for w in settings.watchlist] == [("rtx 5070 ti", 750.0)]


def test_discord_settings_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "abc")
    monkeypatch.setenv("DISCORD_GUILD_ID", "123")
    monkeypatch.delenv("DISCORD_WATCH_CHANNEL_ID", raising=False)
    settings = load_settings(None, env_file=None)
    assert settings.discord["token"] == "abc"
    assert settings.discord["guild_id"] == 123
    assert settings.discord["watch_channel_id"] is None
    assert settings.discord["max_watches_per_user"] == 3
