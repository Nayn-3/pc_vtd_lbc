from datetime import datetime, timedelta

from pc_bot.models import Listing
from pc_bot.monitoring import Monitor
from pc_bot.runner import CycleStats


class Clock:
    def __init__(self):
        self.now = datetime(2026, 10, 30, 10, 0)

    def __call__(self):
        return self.now


def make(storage, hour=21):
    clock, messages = Clock(), []
    monitor = Monitor({"alert_after_minutes": 30, "daily_report_hour": hour},
                      lambda text: messages.append(text) or True, storage, clock)
    return monitor, clock, messages


def test_silent_source_alerts_once_then_recovers(storage):
    monitor, clock, messages = make(storage)
    monitor.reset(["vinted", "leboncoin"])
    clock.now += timedelta(minutes=20)
    monitor.source_ok("vinted")
    clock.now += timedelta(minutes=15)
    assert monitor.check_health(["vinted", "leboncoin"]) == ["leboncoin"]
    assert monitor.check_health(["vinted", "leboncoin"]) == []  # une seule alerte
    assert "leboncoin" in messages[0] and "diagnose" in messages[0]
    monitor.source_ok("leboncoin")
    assert messages[-1].startswith("✅ leboncoin")


def test_long_outage_repeats_alert_and_reports_duration(storage):
    monitor, clock, messages = make(storage)
    monitor.reset(["vinted"])
    clock.now += timedelta(minutes=35)
    assert monitor.check_health(["vinted"]) == ["vinted"]
    clock.now += timedelta(minutes=119)
    assert monitor.check_health(["vinted"]) == []
    clock.now += timedelta(minutes=1)
    assert monitor.check_health(["vinted"]) == ["vinted"]  # rappel après 2 h
    assert "toujours" in messages[-1] and "2 h 35" in messages[-1]
    clock.now += timedelta(minutes=10)
    monitor.source_ok("vinted")
    assert messages[-1].startswith("✅ vinted") and "2 h 45" in messages[-1]


def test_repeat_disabled(storage):
    clock, messages = Clock(), []
    monitor = Monitor({"alert_after_minutes": 30, "repeat_alert_minutes": 0},
                      lambda text: messages.append(text) or True, storage, clock)
    monitor.reset(["vinted"])
    clock.now += timedelta(minutes=35)
    assert monitor.check_health(["vinted"]) == ["vinted"]
    clock.now += timedelta(hours=10)
    assert monitor.check_health(["vinted"]) == []


def test_reset_after_quiet_hours_avoids_false_alert(storage):
    monitor, clock, messages = make(storage)
    monitor.reset(["vinted"])
    clock.now += timedelta(hours=5)
    monitor.reset(["vinted"])
    assert monitor.check_health(["vinted"]) == []


def test_daily_report_once_per_day(storage):
    monitor, clock, messages = make(storage, hour=21)
    stats = CycleStats(fetched=1500, analyzed=40, errors=1)
    stats.outcomes.update({"envoyées": 2, "alertes perso": 1, "ventes détectées": 3})
    monitor.record_cycle(stats)
    monitor.record_block("leboncoin")
    listing = Listing("vinted", "1", "RTX 3070 Gaming X", 180, "https://x/1")
    storage.save_listing(listing, "gpu")
    storage.mark_notified(listing.uid, 180)
    assert not monitor.maybe_send_report()  # 10 h : trop tôt
    clock.now = clock.now.replace(hour=21, minute=5)
    assert monitor.maybe_send_report()
    report = messages[-1]
    assert "du 29/10 21:00 au 30/10 21:05" in report
    assert "1 500 annonces lues" in report and "2 bonnes affaires" in report
    assert "leboncoin ×1" in report and "RTX 3070 Gaming X" in report
    clock.now += timedelta(hours=1)
    assert not monitor.maybe_send_report()  # déjà envoyé aujourd'hui
    clock.now += timedelta(days=1)
    assert monitor.maybe_send_report()
    assert "0 tournées" in messages[-1]


def test_restart_keeps_counters_and_sends_one_report(storage):
    """Régression : un redémarrage après 21 h renvoyait un résumé ne couvrant que 2 minutes."""
    monitor, clock, messages = make(storage, hour=21)
    for _ in range(3):
        monitor.record_cycle(CycleStats(fetched=1000, analyzed=10))
    clock.now = clock.now.replace(hour=21, minute=1)
    assert monitor.maybe_send_report()
    assert "3 tournées, 3 000 annonces lues" in messages[-1]
    # Redémarrage du bot à 21 h 15 : nouvel objet, même base.
    restarted, clock2, messages2 = make(storage, hour=21)
    clock2.now = clock.now.replace(minute=15)
    restarted.record_cycle(CycleStats(fetched=1000, analyzed=10))
    assert not restarted.maybe_send_report()
    # L'activité de 21 h 15 compte pour le résumé du lendemain.
    clock2.now += timedelta(days=1)
    assert restarted.maybe_send_report()
    assert "1 tournées, 1 000 annonces lues" in messages2[-1]


def test_report_disabled(storage):
    monitor, clock, messages = make(storage, hour=None)
    clock.now = clock.now.replace(hour=23)
    assert not monitor.maybe_send_report()
