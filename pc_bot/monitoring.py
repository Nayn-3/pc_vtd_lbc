"""Surveillance du bon fonctionnement et résumé quotidien envoyés sur Discord."""

from __future__ import annotations

import logging
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .analyzer import euros

log = logging.getLogger(__name__)


@dataclass
class DayStats:
    cycles: int = 0
    fetched: int = 0
    analyzed: int = 0
    deals: int = 0
    watch_alerts: int = 0
    sales: int = 0
    errors: int = 0
    blocks: Counter[str] = field(default_factory=Counter)


def _thousands(value: int) -> str:
    return f"{value:,}".replace(",", " ")


class Monitor:
    """Prévient si une source ne renvoie plus rien et publie un bilan chaque jour."""

    def __init__(self, config: dict[str, Any], status: Callable[[str], bool], storage: Any,
                 now: Callable[[], datetime] = datetime.now):
        self.alert_after = timedelta(minutes=config.get("alert_after_minutes", 30))
        self.report_hour: int | None = config.get("daily_report_hour")
        self.status = status
        self.storage = storage
        self.now = now
        self.day = DayStats()
        self.last_ok: dict[str, datetime] = {}
        self.alerted: set[str] = set()
        self.last_report: datetime | None = None
        self.started = now()

    # -- Santé des sources --------------------------------------------------------------

    def reset(self, sources: list[str]) -> None:
        """Repart de zéro (démarrage, fin des heures creuses) pour éviter les fausses alertes."""
        now = self.now()
        for name in sources:
            self.last_ok[name] = now

    def source_ok(self, name: str) -> None:
        self.last_ok[name] = self.now()
        if name in self.alerted:
            self.alerted.discard(name)
            self.status(f"✅ {name} renvoie de nouveau des annonces.")

    def check_health(self, sources: list[str]) -> list[str]:
        """Sources silencieuses depuis trop longtemps (une alerte par incident)."""
        now = self.now()
        silent = []
        for name in sources:
            last = self.last_ok.setdefault(name, now)
            if now - last >= self.alert_after and name not in self.alerted:
                self.alerted.add(name)
                silent.append(name)
                minutes = (now - last).total_seconds() / 60
                log.warning("%s ne renvoie plus d'annonces depuis %.0f min", name, minutes)
                self.status(
                    f"⚠️ **{name}** ne renvoie plus aucune annonce depuis {minutes:.0f} min "
                    "(blocage durable ou format du site modifié). Lance "
                    "`python -m pc_bot diagnose` sur le PC du bot."
                )
        return silent

    # -- Bilan quotidien ----------------------------------------------------------------

    def record_cycle(self, stats: Any) -> None:
        self.day.cycles += 1
        self.day.fetched += stats.fetched
        self.day.analyzed += stats.analyzed
        self.day.deals += stats.outcomes.get("envoyées", 0)
        self.day.watch_alerts += stats.outcomes.get("alertes perso", 0)
        self.day.sales += stats.outcomes.get("ventes détectées", 0)
        self.day.errors += stats.errors

    def record_block(self, name: str) -> None:
        self.day.blocks[name] += 1

    def report_due(self) -> bool:
        if self.report_hour is None:
            return False
        now = self.now()
        if now.hour < self.report_hour:
            return False
        return self.last_report is None or self.last_report.date() < now.date()

    def maybe_send_report(self) -> bool:
        if not self.report_due():
            return False
        self.status(self.build_report())
        self.last_report = self.now()
        self.day = DayStats()
        return True

    def build_report(self) -> str:
        now = self.now()
        since = self.last_report or self.started
        day = self.day
        lines = [
            f"📊 **Résumé du {now:%d/%m}** (depuis {since:%d/%m %H:%M})",
            f"• {day.cycles} tournées, {_thousands(day.fetched)} annonces lues, "
            f"{_thousands(day.analyzed)} analysées",
            f"• {day.deals} bonnes affaires envoyées, {day.watch_alerts} alertes de souhaits",
            f"• {day.sales} annonces parties détectées (ventes)",
        ]
        if day.blocks:
            lines.append("• Blocages : " + ", ".join(f"{name} ×{n}"
                                                    for name, n in day.blocks.items()))
        if day.errors:
            lines.append(f"• {day.errors} recherches en erreur")
        # La base stocke des dates UTC : on compare dans le même fuseau.
        deals = self.storage.notified_since(since.astimezone(UTC))
        if deals:
            lines.append("\n**Affaires envoyées :**")
            for source, title, price, url in deals[-8:]:
                lines.append(f"• [{title[:60]}]({url}) — {euros(price or 0)} ({source})")
        fastest = self.fastest_sellers(now - timedelta(days=7))
        if fastest:
            lines.append("\n**Modèles qui partent le plus vite (7 j) :**")
            lines.extend(f"• {key.split(':', 1)[1]} : ~{days:.0f} j, {n} ventes, médiane "
                         f"{euros(price)}" for key, days, n, price in fastest)
        return "\n".join(lines)

    def fastest_sellers(self, since: datetime, limit: int = 5, min_sales: int = 3
                        ) -> list[tuple[str, float, int, float]]:
        result = []
        for key, sales in self.storage.sales_by_model(since.astimezone(UTC)).items():
            if len(sales) >= min_sales:
                result.append((key, statistics.median(s.days_on_market for s in sales),
                               len(sales), statistics.median(s.price for s in sales)))
        return sorted(result, key=lambda row: row[1])[:limit]
