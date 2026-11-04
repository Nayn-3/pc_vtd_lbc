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
        config_watches = []

        def all_watches(self):
            raise AssertionError("connexion SQLite d'un autre thread")

    text = describe_status(FakeBot(), [])
    assert "vinted" in text and "leboncoin" in text and "0 souhait" in text


def test_status_works_from_another_thread(tmp_path):
    """Régression : /statut levait « SQLite objects created in a thread... »."""
    import threading

    from pc_bot.watches import Watch, WatchStore

    class FakeBot:
        sources, last_cycle_at, last_stats, blocked_sources = [], None, None, set()
        config_watches = []

    path = tmp_path / "db.sqlite"
    WatchStore(path).add(Watch("42", "alice", "rtx 3070", "gpu:rtx 3070", 250))
    result = {}

    def discord_thread():
        result["text"] = describe_status(FakeBot(), WatchStore(path).all())

    thread = threading.Thread(target=discord_thread)
    thread.start()
    thread.join()
    assert "1 souhait(s) pour 1 personne(s)" in result["text"]


def test_bot_registers_commands(tmp_path, monkeypatch):
    from pc_bot.config import load_settings
    from pc_bot.discord_bot import DiscordBot

    monkeypatch.setenv("DISCORD_BOT_TOKEN", "x")
    settings = load_settings(None, env_file=None)
    settings.general["database"] = str(tmp_path / "db.sqlite")
    bot = DiscordBot(settings, lambda: "ok")
    names = {command.qualified_name for command in bot.tree.walk_commands()}
    assert {"souhait ajouter", "souhait liste", "souhait retirer", "souhait test", "prix",
            "statut", "salons liste", "salons creer", "salons test", "leaderboard",
            "ignorer", "stock liste", "stock ajouter", "stock vendu", "stock retirer",
            "stock bilan", "pc configs", "pc rentabilite", "redemarrer"} <= names


def test_alert_buttons_survive_restarts():
    import asyncio
    import re

    from pc_bot.discord_bot import BuyButton, SkipButton, alert_view, price_value

    async def build():
        return [item.custom_id for item in alert_view("leboncoin:3012345678").children]

    ids = asyncio.run(build())
    assert ids == ["pcbot:buy:leboncoin:3012345678", "pcbot:skip:leboncoin:3012345678"]
    assert re.fullmatch(BuyButton.__discord_ui_compiled_template__, ids[0])["uid"] == \
        "leboncoin:3012345678"
    assert re.fullmatch(SkipButton.__discord_ui_compiled_template__, ids[1])
    assert price_value("245,50 €") == 245.5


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


def test_dm_error_messages():
    from types import SimpleNamespace

    from pc_bot.discord_bot import dm_error_message

    def error(code, text):
        response = SimpleNamespace(status=403 if code == 50007 else 400, reason="x")
        return discord.HTTPException(response, {"code": code, "message": text})

    assert "code 50007" in dm_error_message(error(50007, "Cannot send messages to this user"))
    assert "membre" in dm_error_message(error(50278, "no mutual guilds"))
    other = dm_error_message(error(50035, "Invalid Form Body"))
    assert "code 50035" in other and "Invalid Form Body" in other


def test_stop_survives_second_ctrl_c(tmp_path, monkeypatch):
    import asyncio
    import threading

    from pc_bot.config import load_settings
    from pc_bot.discord_bot import DiscordBot

    monkeypatch.setenv("DISCORD_BOT_TOKEN", "x")
    settings = load_settings(None, env_file=None)
    settings.general["database"] = str(tmp_path / "db.sqlite")
    bot = DiscordBot(settings, lambda: "ok")
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    bot._loop = loop

    class Interrupted:
        def result(self, timeout):
            raise KeyboardInterrupt

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", lambda coro, loop: coro.close()
                        or Interrupted())
    bot.stop()  # ne lève rien
    loop.call_soon_threadsafe(loop.stop)


def test_resolve_channel_by_name_or_id():
    from types import SimpleNamespace

    from pc_bot.discord_bot import resolve_channel

    channels = [SimpleNamespace(id=1, name="gpu"), SimpleNamespace(id=2, name="carte-mere")]
    assert resolve_channel(channels, "#Carte-Mere").id == 2
    assert resolve_channel(channels, "1").name == "gpu"
    assert resolve_channel(channels, "ram") is None


def test_channel_labels_lists_categories_and_routes():
    from pc_bot.discord_bot import channel_labels

    rows = channel_labels({"channels": {"gpu": "gpu", "default": "bot-status", "watch": None},
                           "routes": [{"platform": "AM5", "channel": "am5"}]})
    assert rows == [("Carte graphique", "gpu"), ("État du bot / défaut", "bot-status"),
                    ("Règle (platform=AM5)", "am5")]


def test_default_channels_match_the_server_layout():
    from pc_bot.config import load_default_config

    channels = load_default_config()["discord"]["channels"]
    assert {channels[k] for k in ("gpu", "cpu", "motherboard", "ram", "ssd", "psu", "kit",
                                  "default")} == {"gpu", "cpu", "carte-mere", "ram", "ssd",
                                                  "alim", "kits", "bot-status"}


def test_modal_label_fits_discord_limit():
    from pc_bot.discord_bot import MODAL_LABEL_MAX, modal_label

    long = modal_label("Prix payé pour : ", "Kingston Fury Beast RGB 32GB 2x16GB DDR4 3600MHz CL18")
    assert len(long) == MODAL_LABEL_MAX and long.endswith("…")
    assert modal_label("Prix payé pour : ", "RTX 3070") == "Prix payé pour : RTX 3070"
    assert modal_label("Prix payé pour : ", "   ") == "Prix payé pour : l'annonce"


def test_expired_interaction_detected():
    from types import SimpleNamespace

    import discord
    from discord import app_commands

    from pc_bot.discord_bot import is_expired_interaction

    def not_found(code):
        response = SimpleNamespace(status=404, reason="Not Found")
        return discord.NotFound(response, {"code": code, "message": "Unknown interaction"})

    wrapped = app_commands.CommandInvokeError(SimpleNamespace(name="creer"), not_found(10062))
    assert is_expired_interaction(wrapped)
    assert not is_expired_interaction(not_found(10008))
    assert not is_expired_interaction(ValueError())


def test_restart_command_forwards_request(tmp_path, monkeypatch):
    from pc_bot.config import load_settings
    from pc_bot.discord_bot import DiscordBot

    monkeypatch.setenv("DISCORD_BOT_TOKEN", "x")
    settings = load_settings(None, env_file=None)
    settings.general["database"] = str(tmp_path / "db.sqlite")
    assert "indisponible" in DiscordBot(settings, lambda: "ok").request_restart("yann")
    reasons = []
    bot = DiscordBot(settings, lambda: "ok", on_restart=reasons.append)
    assert "fin de la tournée" in bot.request_restart("yann")
    assert reasons == ["Redémarrage demandé par yann"]
