from datetime import datetime, time, timedelta

import pytest

from pc_bot import restart
from pc_bot.restart import Restarter, RestartRequested, parse_time


class Clock:
    """Horloge factice : attendre fait avancer le temps."""

    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now


def make(at, start):
    clock = Clock(start)
    restarter = Restarter(at, clock)

    def fake_wait(seconds):
        clock.now += timedelta(seconds=seconds)
        return restarter._event.is_set()

    restarter._event.wait = fake_wait
    return restarter, clock


def test_parse_time():
    assert parse_time("04:30") == time(4, 30)
    assert parse_time("4h") == time(4, 0)
    assert parse_time(5) == time(5, 0)
    assert parse_time(None) is None and parse_time("") is None
    with pytest.raises(ValueError, match="restart_time"):
        parse_time("25:00")


def test_next_restart_tonight_or_tomorrow():
    restarter, _ = make(time(4, 0), datetime(2026, 11, 4, 22, 0))
    assert restarter.deadline == datetime(2026, 11, 5, 4, 0)
    # Démarré juste avant l'heure prévue : pas de redémarrage aussitôt, rendez-vous demain.
    restarter, _ = make(time(4, 0), datetime(2026, 11, 5, 3, 30))
    assert restarter.deadline == datetime(2026, 11, 6, 4, 0)


def test_sleep_raises_at_restart_time():
    restarter, clock = make(time(4, 0), datetime(2026, 11, 4, 22, 0))
    restarter.sleep(300)  # pause ordinaire : rien
    assert clock.now == datetime(2026, 11, 4, 22, 5)
    # Longue pause (heures creuses) : interrompue pile à l'heure du redémarrage.
    clock.now = datetime(2026, 11, 5, 2, 0)
    with pytest.raises(RestartRequested, match="nocturne programmé \\(04:00\\)"):
        restarter.sleep(5 * 3600)
    assert clock.now == datetime(2026, 11, 5, 4, 0)


def test_requested_restart_interrupts_the_pause():
    restarter, _ = make(None, datetime(2026, 11, 4, 22, 0))
    assert restarter.deadline is None
    restarter.sleep(10)
    restarter.request("Redémarrage demandé par yann")
    with pytest.raises(RestartRequested, match="demandé par yann"):
        restarter.sleep(300)


def test_restart_process_reexecs_same_command(monkeypatch):
    calls = []
    monkeypatch.setattr(restart.os, "name", "posix")
    monkeypatch.setattr(restart.os, "execv", lambda exe, args: calls.append((exe, args)))
    monkeypatch.setattr(restart.sys, "argv", ["/x/pc_bot/__main__.py", "-v", "run"])
    monkeypatch.delenv(restart.RESTARTED_ENV, raising=False)
    restart.restart_process()
    exe, args = calls[0]
    assert args == [exe, "-m", "pc_bot", "-v", "run"]
    assert restart.os.environ[restart.RESTARTED_ENV] == "1"


def test_restart_on_windows_asks_launcher(monkeypatch):
    monkeypatch.setattr(restart.os, "name", "nt")
    monkeypatch.setenv("PC_BOT_SUPERVISED", "1")
    monkeypatch.delenv(restart.RESTARTED_ENV, raising=False)
    assert restart.restart_process() == restart.RESTART_EXIT_CODE
