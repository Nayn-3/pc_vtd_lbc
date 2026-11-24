"""Chien de garde : repère une panne pendant une tournée et redémarre le bot tout seul.

La surveillance de ``Monitor`` ne s'exécute qu'à la fin d'une tournée : quand une tournée reste
coincée (réseau figé, site qui ne répond plus), elle se tait pendant des heures. Le chien de
garde tourne dans son propre thread, vérifie l'état du bot chaque minute et, en cas de panne :

1. prévient sur Discord tout de suite ;
2. redémarre le bot (sessions neuves), ce qui suffit souvent ;
3. après le redémarrage, confirme sur Discord si la panne est réglée.

Les redémarrages automatiques sont espacés (``restart_cooldown_minutes``) et plafonnés par
jour pour éviter une boucle si la panne persiste ; l'historique est gardé en base car le
processus repart de zéro à chaque fois.

Il repère aussi la mise en veille de l'ordinateur (l'horloge murale avance pendant la veille,
pas l'horloge monotone) : ce n'est pas une panne, rien n'est redémarré, mais le message
explique le trou dans les recherches.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

log = logging.getLogger(__name__)

PENDING_KEY = "auto_restart_pending"
HISTORY_KEY = "auto_restarts"


def _duration(minutes: float) -> str:
    hours, rest = divmod(round(minutes), 60)
    return f"{hours} h {rest:02d}" if hours else f"{rest} min"


class Watchdog:
    def __init__(self, config: dict[str, Any], *, monitor: Any, storage: Any,
                 status: Callable[[str], Any], sources: list[str],
                 progress: Callable[[], tuple[bool, float]],
                 is_quiet: Callable[[], bool], is_paused: Callable[[str], bool],
                 restart: Callable[[], Any], on_wake: Callable[[], None] = lambda: None,
                 now: Callable[[], datetime] = datetime.now,
                 wall: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic):
        self.enabled = config.get("enabled", True)
        self.check_seconds = config.get("check_seconds", 60)
        self.stuck_after = timedelta(minutes=config.get("stuck_minutes", 20))
        self.auto_restart = config.get("auto_restart", True)
        self.cooldown = timedelta(minutes=config.get("restart_cooldown_minutes", 60))
        self.max_per_day = config.get("max_restarts_per_day", 4)
        self.sleep_gap = config.get("sleep_gap_minutes", 3) * 60
        self.monitor = monitor
        self.storage = storage
        self.status = status
        self.sources = sources
        self.progress = progress
        self.is_quiet = is_quiet
        self.is_paused = is_paused
        self.restart = restart
        self.on_wake = on_wake
        self.now = now
        self.wall = wall
        self.monotonic = monotonic
        self._last_wall, self._last_mono = wall(), monotonic()
        # Incident déjà signalé sans redémarrage possible : pas de répétition à chaque minute.
        self._reported: dict[str, datetime] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- Thread -------------------------------------------------------------------------

    def start(self) -> None:
        if not self.enabled:
            return
        self._thread = threading.Thread(target=self._loop, name="watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.check_seconds):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - le chien de garde ne doit jamais tomber
                log.exception("Chien de garde : vérification impossible")

    # -- Vérification -------------------------------------------------------------------

    def tick(self) -> str | None:
        """Une vérification. Renvoie ce qui a été constaté (pour les tests et les logs)."""
        slept = self._slept_minutes()
        if slept:
            self._on_wake(slept)
            return "veille"
        if self.is_quiet():
            return None
        incident = self._incident()
        if incident is None:
            self._reported.clear()
            return None
        return self._handle(*incident)

    def _slept_minutes(self) -> float:
        wall, mono = self.wall(), self.monotonic()
        gap = (wall - self._last_wall) - (mono - self._last_mono)
        self._last_wall, self._last_mono = wall, mono
        return gap / 60 if gap >= self.sleep_gap else 0.0

    def _on_wake(self, minutes: float) -> None:
        log.warning("Réveil après %.0f min de veille de l'ordinateur", minutes)
        self.monitor.reset(self.sources)
        self.on_wake()
        if minutes >= 10:
            self.status(
                f"💤 L'ordinateur était en veille pendant {_duration(minutes)} : aucune recherche "
                "pendant ce temps. Le bot reprend. Pour l'éviter, laisse le Mac sur secteur et "
                "active « Empêcher la suspension automatique lorsque l'écran est éteint » "
                "(Réglages Système > Batterie > Options)."
            )

    def _incident(self) -> tuple[str, str] | None:
        """(type, description) de la panne en cours, ou None si tout va bien."""
        now = self.now()
        busy, last_progress = self.progress()
        idle = timedelta(seconds=self.wall() - last_progress)
        if busy and idle >= self.stuck_after:
            return "stuck", (f"la tournée est bloquée depuis {_duration(idle.total_seconds() / 60)}"
                             " (aucune recherche terminée)")
        for name in self.sources:
            last = self.monitor.last_ok.get(name)
            if last is None or self.is_paused(name):
                continue  # pause volontaire après un blocage : déjà signalée
            silent = now - last
            if silent >= self.monitor.alert_after:
                return f"silent:{name}", (f"{name} ne renvoie plus aucune annonce depuis "
                                          f"{_duration(silent.total_seconds() / 60)}")
        return None

    def _handle(self, kind: str, description: str) -> str:
        allowed, reason = self._restart_allowed()
        if allowed:
            log.warning("Chien de garde : %s, redémarrage automatique", description)
            self._remember_restart(description)
            self.status(f"🔧 Panne détectée : {description}. Redémarrage automatique pour "
                        "tenter de la régler (cela suffit souvent)…")
            self.restart()
            return "restart"
        previous = self._reported.get(kind)
        if previous is None or self.now() - previous >= self.monitor.repeat_after:
            self._reported[kind] = self.now()
            log.warning("Chien de garde : %s (%s)", description, reason)
            self.status(f"⚠️ Panne : {description}. {reason} Lance "
                        "`./lancer.sh diagnose -b chrome` dans le dossier du bot.")
        return "alert"

    # -- Historique des redémarrages (en base : le processus repart de zéro) -----------

    def _history(self) -> list[datetime]:
        raw = self.storage.get_meta(HISTORY_KEY)
        try:
            return [datetime.fromisoformat(value) for value in json.loads(raw or "[]")]
        except (ValueError, TypeError):
            return []

    def _restart_allowed(self) -> tuple[bool, str]:
        if not self.auto_restart:
            return False, "Redémarrage automatique désactivé."
        now = self.now()
        history = [when for when in self._history() if now - when < timedelta(days=1)]
        if history and now - history[-1] < self.cooldown:
            nxt = history[-1] + self.cooldown
            return False, (f"Le redémarrage automatique de {history[-1]:%H:%M} n'a pas suffi ; "
                           f"prochaine tentative possible à {nxt:%H:%M}.")
        if len(history) >= self.max_per_day:
            return False, (f"Déjà {len(history)} redémarrages automatiques en 24 h : "
                           "intervention manuelle nécessaire.")
        return True, ""

    def _remember_restart(self, description: str) -> None:
        now = self.now()
        history = [when for when in self._history() if now - when < timedelta(days=1)]
        history.append(now)
        self.storage.set_meta(HISTORY_KEY, json.dumps([when.isoformat() for when in history]))
        self.storage.set_meta(PENDING_KEY, json.dumps({"reason": description,
                                                       "at": now.isoformat()}))

    # -- Après un redémarrage automatique ------------------------------------------------

    def pending_reason(self) -> str | None:
        """Cause du redémarrage automatique qui vient d'avoir lieu (message de démarrage)."""
        raw = self.storage.get_meta(PENDING_KEY)
        if not raw:
            return None
        try:
            return json.loads(raw).get("reason")
        except ValueError:
            return None

    def after_cycle(self, fetched: int) -> None:
        """Première tournée réussie après un redémarrage automatique : panne réglée."""
        if fetched and self.storage.get_meta(PENDING_KEY):
            reason = self.pending_reason() or "panne"
            self.storage.set_meta(PENDING_KEY, "")
            log.info("Le redémarrage automatique a réglé la panne (%s)", reason)
            self.status(f"✅ Le redémarrage automatique a réglé la panne ({reason}) : "
                        f"{fetched} annonces lues à nouveau.")
