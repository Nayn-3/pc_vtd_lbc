"""Surveillance du bon fonctionnement et résumé quotidien envoyés sur Discord."""

from __future__ import annotations

import logging
import statistics
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .analyzer import euros

log = logging.getLogger(__name__)


def _thousands(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def _duration(minutes: float) -> str:
    """95 -> « 1 h 35 », 40 -> « 40 min »."""
    hours, rest = divmod(round(minutes), 60)
    return f"{hours} h {rest:02d}" if hours else f"{rest} min"


class Monitor:
    """Prévient si une source ne renvoie plus rien et publie un bilan chaque jour."""

    def __init__(self, config: dict[str, Any], status: Callable[[str], bool], storage: Any,
                 now: Callable[[], datetime] = datetime.now):
        self.alert_after = timedelta(minutes=config.get("alert_after_minutes", 30))
        # Rappel tant que la panne dure (0 ou null : une seule alerte par incident).
        self.repeat_after = timedelta(minutes=config.get("repeat_alert_minutes", 120) or 0)
        self.report_hour: int | None = config.get("daily_report_hour")
        self.status = status
        self.storage = storage
        self.now = now
        self.last_ok: dict[str, datetime] = {}
        # Source -> heure de la dernière alerte envoyée pour l'incident en cours.
        self.alerted: dict[str, datetime] = {}

    # -- Santé des sources --------------------------------------------------------------

    def reset(self, sources: list[str]) -> None:
        """Repart de zéro (démarrage, fin des heures creuses) pour éviter les fausses alertes."""
        now = self.now()
        for name in sources:
            self.last_ok[name] = now

    def source_ok(self, name: str) -> None:
        now = self.now()
        last = self.last_ok.get(name, now)
        self.last_ok[name] = now
        if self.alerted.pop(name, None) is not None:
            minutes = (now - last).total_seconds() / 60
            log.info("%s renvoie de nouveau des annonces après %.0f min", name, minutes)
            self.status(f"✅ {name} renvoie de nouveau des annonces (panne de "
                        f"{_duration(minutes)}).")

    def check_health(self, sources: list[str]) -> list[str]:
        """Sources silencieuses depuis trop longtemps : une alerte, puis un rappel régulier."""
        now = self.now()
        silent = []
        for name in sources:
            last = self.last_ok.setdefault(name, now)
            if now - last < self.alert_after:
                continue
            previous = self.alerted.get(name)
            if previous is not None and (not self.repeat_after
                                         or now - previous < self.repeat_after):
                continue
            self.alerted[name] = now
            silent.append(name)
            minutes = (now - last).total_seconds() / 60
            prefix = "toujours " if previous is not None else ""
            log.warning("%s ne renvoie %splus d'annonces depuis %.0f min", name, prefix, minutes)
            self.status(
                f"⚠️ **{name}** ne renvoie {prefix}plus aucune annonce depuis "
                f"{_duration(minutes)} "
                    "(blocage durable ou format du site modifié). Lance "
                    "`./lancer.sh diagnose -b chrome` dans le dossier du bot."
                )
        return silent

    # -- Bilan quotidien ----------------------------------------------------------------

    # Compteurs et date du dernier résumé sont en base : un redémarrage ne fait rien perdre
    # et ne déclenche pas de second résumé. Une période va de l'heure du résumé de la veille
    # à celle du jour ; l'activité après l'heure du résumé compte pour le lendemain.

    def period(self, now: datetime | None = None) -> str:
        now = now or self.now()
        day = now.date()
        if self.report_hour is not None and now.hour >= self.report_hour:
            day += timedelta(days=1)
        return day.isoformat()

    def record_cycle(self, stats: Any) -> None:
        self.storage.add_counters(self.period(), {
            "cycles": 1,
            "fetched": stats.fetched,
            "analyzed": stats.analyzed,
            "deals": stats.outcomes.get("envoyées", 0),
            "watch_alerts": stats.outcomes.get("alertes perso", 0),
            "sales": stats.outcomes.get("ventes détectées", 0),
            "errors": stats.errors,
        })

    def record_block(self, name: str) -> None:
        self.storage.add_counters(self.period(), {f"block:{name}": 1})

    def report_due(self) -> bool:
        if self.report_hour is None:
            return False
        now = self.now()
        return (now.hour >= self.report_hour
                and self.storage.get_meta("last_report_day") != now.date().isoformat())

    def maybe_send_report(self) -> bool:
        if not self.report_due():
            return False
        now = self.now()
        self.status(self.build_report())
        self.storage.set_meta("last_report_day", now.date().isoformat())
        self.storage.set_meta("last_report_at", now.astimezone(UTC).isoformat())
        return True

    def build_report(self) -> str:
        now = self.now()
        counters = self.storage.counters(now.date().isoformat())
        last = self.storage.get_meta("last_report_at")
        since = datetime.fromisoformat(last) if last else now.astimezone(UTC) - timedelta(days=1)
        start = now.replace(hour=self.report_hour or 0, minute=0) - timedelta(days=1)
        lines = [
            f"📊 **Résumé du {now:%d/%m}** (du {start:%d/%m %H:%M} au {now:%d/%m %H:%M})",
            f"• {counters.get('cycles', 0)} tournées, {_thousands(counters.get('fetched', 0))} "
            f"annonces lues, {_thousands(counters.get('analyzed', 0))} analysées",
            f"• {counters.get('deals', 0)} bonnes affaires envoyées, "
            f"{counters.get('watch_alerts', 0)} alertes de souhaits",
            f"• {counters.get('sales', 0)} annonces parties détectées (ventes)",
        ]
        blocks = {k.split(":", 1)[1]: v for k, v in counters.items() if k.startswith("block:")}
        if blocks:
            lines.append("• Blocages : " + ", ".join(f"{name} ×{n}" for name, n in blocks.items()))
        if counters.get("errors"):
            lines.append(f"• {counters['errors']} recherches en erreur")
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
