import json
from datetime import datetime, timedelta

from pc_bot.monitoring import Monitor
from pc_bot.watchdog import HISTORY_KEY, PENDING_KEY, Watchdog


class Clock:
    """Horloges murale et monotone pilotées par le test (la veille n'avance que la murale)."""

    def __init__(self):
        self.dt = datetime(2026, 11, 24, 14, 0)
        self.wall = 1_000_000.0
        self.mono = 500.0

    def advance(self, minutes, asleep=False):
        self.dt += timedelta(minutes=minutes)
        self.wall += minutes * 60
        if not asleep:
            self.mono += minutes * 60


def make(storage, clock, *, busy=False, last_progress=None, quiet=False, paused=(),
         config=None):
    messages, restarts = [], []
    monitor = Monitor({"alert_after_minutes": 30, "repeat_alert_minutes": 120},
                      lambda text: messages.append(text) or True, storage, lambda: clock.dt)
    state = {"busy": busy, "last": last_progress if last_progress is not None else clock.wall}
    dog = Watchdog(config or {}, monitor=monitor, storage=storage,
                   status=lambda text: messages.append(text),
                   sources=["vinted", "leboncoin"],
                   progress=lambda: (state["busy"], state["last"]),
                   is_quiet=lambda: quiet, is_paused=lambda name: name in paused,
                   restart=lambda: restarts.append(clock.dt),
                   now=lambda: clock.dt, wall=lambda: clock.wall, monotonic=lambda: clock.mono)
    monitor.reset(dog.sources)
    return dog, monitor, state, messages, restarts


def test_stuck_cycle_triggers_restart_and_is_resolved_after(storage):
    """Vu le 07/11/2026 : une tournée de 5 h, alerte seulement à la fin."""
    clock = Clock()
    dog, monitor, state, messages, restarts = make(storage, clock, busy=True)
    clock.advance(10)
    monitor.reset(dog.sources)  # les sources répondaient encore il y a peu
    assert dog.tick() is None
    clock.advance(11)
    monitor.reset(dog.sources)
    assert dog.tick() == "restart"
    assert restarts == [clock.dt]
    assert "bloquée depuis 21 min" in messages[-1] and "Redémarrage automatique" in messages[-1]
    assert json.loads(storage.get_meta(PENDING_KEY))["reason"].startswith("la tournée")
    # Après le redémarrage (nouveau processus), la première tournée réussie le confirme.
    assert dog.pending_reason().startswith("la tournée est bloquée")
    dog.after_cycle(0)
    assert "réglé" not in messages[-1]
    dog.after_cycle(1500)
    assert "réglé la panne" in messages[-1] and "1500 annonces" in messages[-1]
    assert not storage.get_meta(PENDING_KEY)


def test_silent_source_restart_then_cooldown_and_daily_cap(storage):
    clock = Clock()
    dog, monitor, state, messages, restarts = make(storage, clock)
    clock.advance(31)
    monitor.source_ok("vinted")  # seul Leboncoin est muet
    assert dog.tick() == "restart"
    assert "leboncoin ne renvoie plus aucune annonce depuis 31 min" in messages[-1]
    # Toujours en panne juste après : pas de second redémarrage avant une heure.
    clock.advance(5)
    monitor.source_ok("vinted")
    assert dog.tick() == "alert"
    assert "n'a pas suffi" in messages[-1]
    count = len(messages)
    clock.advance(1)
    monitor.source_ok("vinted")
    assert dog.tick() == "alert"
    assert len(messages) == count  # pas de répétition à chaque minute
    assert len(restarts) == 1
    # Plafond quotidien.
    storage.set_meta(HISTORY_KEY, json.dumps(
        [(clock.dt - timedelta(hours=h)).isoformat() for h in (2, 4, 6, 8)]))
    dog._reported.clear()
    assert dog.tick() == "alert"
    assert "Déjà 4 redémarrages" in messages[-1]


def test_paused_or_quiet_sources_are_not_incidents(storage):
    clock = Clock()
    dog, monitor, *_ , restarts = make(storage, clock, paused={"leboncoin", "vinted"})
    clock.advance(45)
    assert dog.tick() is None  # pause volontaire après un blocage, déjà signalée
    clock2 = Clock()
    dog2, monitor2, *_, restarts2 = make(storage, clock2, quiet=True)
    clock2.advance(300)
    assert dog2.tick() is None  # heures creuses
    assert restarts == restarts2 == []


def test_computer_sleep_is_not_a_failure(storage):
    clock = Clock()
    woken = []
    dog, monitor, state, messages, restarts = make(storage, clock, busy=True)
    dog.on_wake = lambda: woken.append(True) or state.update(last=clock.wall)
    clock.advance(1)
    assert dog.tick() is None
    clock.advance(95, asleep=True)
    assert dog.tick() == "veille"
    assert restarts == [] and woken == [True]
    assert "en veille pendant 1 h 35" in messages[-1]
    # Les compteurs repartent du réveil : pas de fausse panne juste après.
    clock.advance(1)
    assert dog.tick() is None


def test_auto_restart_can_be_disabled(storage):
    clock = Clock()
    dog, monitor, state, messages, restarts = make(storage, clock, busy=True,
                                                   config={"auto_restart": False})
    clock.advance(25)
    monitor.reset(dog.sources)
    assert dog.tick() == "alert"
    assert restarts == [] and "désactivé" in messages[-1]
