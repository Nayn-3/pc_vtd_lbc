"""Redémarrage du bot : chaque nuit à heure fixe, ou à la demande (commande Discord).

Le redémarrage n'interrompt jamais une tournée : il a lieu pendant une pause de la boucle
de recherche, qui utilise ``Restarter.sleep`` à la place de ``time.sleep``. Le processus
est ensuite relancé à l'identique (mêmes arguments, même dossier), ce qui recharge aussi le
code et la configuration après une mise à jour.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime, time, timedelta

log = logging.getLogger(__name__)

# Code de sortie qui demande à lancer.bat de relancer le bot (Windows ne sait pas remplacer
# le processus en cours comme macOS et Linux).
RESTART_EXIT_CODE = 75
# Marque le processus relancé, pour adapter le message de démarrage.
RESTARTED_ENV = "PC_BOT_RESTARTED"
# Un démarrage juste avant l'heure prévue ne redémarre pas aussitôt : rendez-vous le lendemain.
MIN_UPTIME = timedelta(hours=1)
# Les attentes sont découpées pour suivre l'horloge (veille du Mac, changement d'heure).
CHECK_EVERY = 60.0


class RestartRequested(BaseException):
    """Levée dans la pause de la boucle de recherche quand il faut redémarrer.

    Hérite de BaseException pour qu'aucun ``except Exception`` ne l'avale en chemin.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def parse_time(value: str | int | None) -> time | None:
    """« 04:30 », « 4h30 », « 4 » ou 4 -> 04:30 / 04:00 ; None ou « » -> désactivé."""
    if value is None or value == "" or value is False:
        return None
    text = str(value).strip().lower().replace("h", ":")
    hours, _, minutes = text.partition(":")
    try:
        return time(int(hours), int(minutes or 0))
    except ValueError as exc:
        raise ValueError(f"general.restart_time invalide : « {value} » (attendu : HH:MM, "
                         "ex. 04:00, ou null pour désactiver)") from exc


class Restarter:
    def __init__(self, at: time | None, now: Callable[[], datetime] = datetime.now):
        self.at = at
        self.now = now
        self._event = threading.Event()
        self._reason = ""
        self.deadline = self._next_deadline(now()) if at else None

    def _next_deadline(self, start: datetime) -> datetime:
        assert self.at is not None
        deadline = datetime.combine(start.date(), self.at)
        while deadline - start < MIN_UPTIME:
            deadline += timedelta(days=1)
        return deadline

    def request(self, reason: str) -> None:
        """Demande un redémarrage dès la prochaine pause (appelable depuis un autre thread)."""
        self._reason = reason
        self._event.set()

    @property
    def pending(self) -> bool:
        return self._event.is_set()

    def sleep(self, seconds: float) -> None:
        """Comme ``time.sleep``, mais lève RestartRequested quand il faut redémarrer."""
        end = self.now() + timedelta(seconds=max(0.0, seconds))
        while True:
            self._check()
            remaining = (end - self.now()).total_seconds()
            if remaining <= 0:
                return
            wait = min(remaining, CHECK_EVERY)
            if self.deadline:
                wait = min(wait, max(0.0, (self.deadline - self.now()).total_seconds()))
            self._event.wait(wait)

    def _check(self) -> None:
        if self._event.is_set():
            raise RestartRequested(self._reason)
        if self.deadline and self.now() >= self.deadline:
            assert self.at is not None
            raise RestartRequested(f"Redémarrage nocturne programmé ({self.at:%H:%M})")


def force_restart() -> None:
    """Redémarre immédiatement depuis n'importe quel thread (chien de garde), même au milieu
    d'une tournée coincée. Sous macOS et Linux, le processus est remplacé ; sous Windows, il
    se termine et lancer.bat (ou un nouveau processus) prend le relais."""
    command = [sys.executable, "-m", "pc_bot", *sys.argv[1:]]
    os.environ[RESTARTED_ENV] = "1"
    log.info("Redémarrage forcé du bot...")
    for handler in logging.getLogger().handlers:
        handler.flush()
    if os.name == "nt":
        if not os.environ.get("PC_BOT_SUPERVISED"):
            subprocess.Popen(command)
            os._exit(0)
        os._exit(RESTART_EXIT_CODE)
    os.execv(sys.executable, command)


def restart_process() -> int:
    """Relance le bot avec les mêmes arguments. Ne revient pas, sauf sous Windows."""
    command = [sys.executable, "-m", "pc_bot", *sys.argv[1:]]
    os.environ[RESTARTED_ENV] = "1"
    log.info("Redémarrage du bot...")
    for handler in logging.getLogger().handlers:
        handler.flush()
    if os.name == "nt":
        if os.environ.get("PC_BOT_SUPERVISED"):
            return RESTART_EXIT_CODE  # lancer.bat relance le bot
        subprocess.Popen(command)
        return 0
    os.execv(sys.executable, command)
    return 0  # pragma: no cover - execv ne revient pas
