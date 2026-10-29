from datetime import UTC, datetime

import pytest

discord = pytest.importorskip("discord")

from pc_bot.discord_bot import describe_status, to_discord_embed  # noqa: E402
from pc_bot.models import Listing  # noqa: E402


def test_alert_converts_to_discord_embed(analyzer):
    listing = Listing("vinted", "1", "MSI RTX 3070", 180, "https://www.vinted.fr/items/1",
                      "Fonctionne parfaitement", published_at=datetime(2026, 10, 29, tzinfo=UTC))
    evaluation = analyzer.evaluate(listing)
    embed = to_discord_embed(analyzer.for_watch(evaluation, 250))
    assert embed.title.startswith("⭐")
    assert embed.url == "https://www.vinted.fr/items/1"
    assert any("liste de souhaits" in field.value for field in embed.fields)


def test_status_text():
    class FakeBot:
        sources = [type("S", (), {"name": "vinted"})()]
        last_cycle_at = None
        last_stats = None
        blocked_sources = {"leboncoin"}

        def all_watches(self):
            return []

    text = describe_status(FakeBot())
    assert "vinted" in text and "leboncoin" in text and "0 souhait" in text


def test_bot_registers_commands(tmp_path, monkeypatch):
    from pc_bot.config import load_settings
    from pc_bot.discord_bot import DiscordBot

    monkeypatch.setenv("DISCORD_BOT_TOKEN", "x")
    settings = load_settings(None, env_file=None)
    settings.general["database"] = str(tmp_path / "db.sqlite")
    bot = DiscordBot(settings, lambda: "ok")
    names = {command.qualified_name for command in bot.tree.walk_commands()}
    assert {"souhait ajouter", "souhait liste", "souhait retirer", "souhait test", "prix",
            "statut"} <= names


def test_ssl_certificates_default_to_certifi(tmp_path, monkeypatch):
    import certifi

    from pc_bot.config import load_settings
    from pc_bot.discord_bot import DiscordBot

    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "x")
    settings = load_settings(None, env_file=None)
    settings.general["database"] = str(tmp_path / "db.sqlite")
    bot = DiscordBot(settings, lambda: "ok")
    monkeypatch.setattr(bot.client, "start", lambda token: _raise_os_error())
    bot._run()
    import os

    assert os.environ["SSL_CERT_FILE"] == certifi.where()


async def _raise_os_error():
    raise OSError("hors ligne")
