import pytest

from pc_bot.cli import SAMPLES, _offline_analyzer, main
from pc_bot.config import load_settings
from pc_bot.models import Listing


@pytest.fixture
def config(tmp_path, monkeypatch):
    for name in list(__import__("os").environ):
        if name.startswith("DISCORD_WEBHOOK_"):
            monkeypatch.delenv(name)
    path = tmp_path / "config.yaml"
    path.write_text(
        f"general:\n  database: '{(tmp_path / 'db.sqlite').as_posix()}'\n  log_file: null\n",
        encoding="utf-8",
    )
    return str(path)


def test_samples_are_all_deals(config):
    from pc_bot.models import Category

    # Une fiche de test par salon (sauf catégories réservées aux listes de souhaits).
    assert set(SAMPLES) == set(Category) - {Category.SBC}
    analyzer = _offline_analyzer(load_settings(config, env_file=None))
    for category, (title, price) in SAMPLES.items():
        evaluation = analyzer.evaluate(Listing("t", "1", title, price, "-", "Testé et fonctionnel"))
        assert evaluation.is_deal, (category, evaluation.rejection)
        assert evaluation.classification.category is category


def test_analyze_command(config, capsys):
    assert main(["-c", config, "analyze", "RTX 3070 pins tordus", "150"]) == 0
    out = capsys.readouterr().out
    assert "Carte graphique" in out
    assert "Défaut réparable" in out


def test_prices_without_history(config, capsys):
    assert main(["-c", config, "prices"]) == 0
    assert "Pas encore d'historique" in capsys.readouterr().out


def test_test_discord_requires_webhooks(config, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert main(["-c", config, "test-discord"]) == 1


def test_backup_contains_env_config_and_database(config, tmp_path, monkeypatch):
    import zipfile

    from pc_bot.storage import Storage

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("DISCORD_BOT_TOKEN=secret\n", encoding="utf-8")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text("pricing: {}\n", encoding="utf-8")
    storage = Storage(tmp_path / "db.sqlite")  # base ouverte, comme bot en marche
    storage.record_price("vinted:1", "gpu:rtx 3070", 250)
    assert main(["-c", config, "sauvegarde", "save.zip"]) == 0
    with zipfile.ZipFile(tmp_path / "save.zip") as archive:
        names = archive.namelist()
        assert ".env" in names and "config/config.yaml" in names
        assert "data/db.sqlite" in names
        db_name = "data/db.sqlite"
        archive.extract(db_name, tmp_path / "restore")
    restored = Storage(tmp_path / "restore" / db_name)
    assert restored.conn.execute("SELECT price FROM price_observations").fetchone() == (250,)
    storage.close()


def test_keep_awake_not_on_linux(monkeypatch):
    from pc_bot.cli import keep_awake

    monkeypatch.setenv("PC_BOT_KEEP_AWAKE", "1")
    monkeypatch.setattr("sys.platform", "linux")
    assert keep_awake() is False


def test_keep_awake_macos_runs_caffeinate_tied_to_bot(monkeypatch):
    import os

    from pc_bot import cli

    calls = []
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/caffeinate")
    monkeypatch.setattr(cli.subprocess, "Popen", lambda args, **kw: calls.append(args))
    monkeypatch.delenv("PC_BOT_CAFFEINATED", raising=False)
    assert cli.keep_awake() is True
    assert calls == [["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]]
    # Après un redémarrage (même pid), pas de second caffeinate.
    assert cli.keep_awake() is True
    assert len(calls) == 1


def test_keep_awake_macos_without_caffeinate(monkeypatch):
    from pc_bot import cli

    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    assert cli.keep_awake() is False
