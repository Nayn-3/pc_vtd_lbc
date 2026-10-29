"""Boucle principale : recherche, analyse, déduplication et notification."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .analyzer import Analyzer, euros
from .catalog import ComponentCatalog
from .config import Settings
from .http import BlockedError, HTTPStatusError, PoliteClient
from .models import Evaluation, Listing
from .notifier import DiscordNotifier
from .pricing import PriceEngine
from .sources import Source
from .sources.leboncoin import LeboncoinSource
from .sources.vinted import VintedSource
from .storage import Storage

log = logging.getLogger(__name__)

SOURCE_TYPES: dict[str, type[Source]] = {"vinted": VintedSource, "leboncoin": LeboncoinSource}
# Après autant d'erreurs HTTP d'affilée, une source est ignorée jusqu'à la tournée suivante.
MAX_CONSECUTIVE_ERRORS = 3
# Une annonce déjà notifiée est re-signalée si son prix baisse d'au moins 10 %.
PRICE_DROP_RATIO = 0.9


@dataclass
class CycleStats:
    fetched: int = 0
    analyzed: int = 0
    deals: int = 0
    errors: int = 0


class Bot:
    def __init__(self, settings: Settings, sources: list[Source], analyzer: Analyzer,
                 storage: Storage, notifier: DiscordNotifier, *,
                 sleep: Callable[[float], None] = time.sleep,
                 now: Callable[[], datetime] = datetime.now):
        self.settings = settings
        self.sources = sources
        self.analyzer = analyzer
        self.storage = storage
        self.notifier = notifier
        self.sleep = sleep
        self.now = now
        self._blocked: set[str] = set()

    # -- Traitement d'une annonce -------------------------------------------------------

    def process(self, source: Source, listing: Listing) -> Evaluation | None:
        stored = self.storage.get_listing(listing.uid)
        if stored and stored.price == listing.price:
            return None
        price_drop = stored is not None and stored.notified_price is not None
        if price_drop and listing.price > stored.notified_price * PRICE_DROP_RATIO:
            self.storage.save_listing(listing, None)
            return None

        evaluation = self.analyzer.evaluate(listing)
        if evaluation.is_deal and not listing.description_checked:
            try:
                source.enrich(listing)
            except BlockedError as exc:
                log.info("Description non récupérée : %s", exc)
            if listing.description_checked or listing.unavailable:
                evaluation = self.analyzer.evaluate(listing)
        self.analyzer.record(evaluation)
        category = evaluation.classification.category
        self.storage.save_listing(listing, category.value if category else None)

        if not evaluation.is_deal:
            log.debug("Ignorée %s « %s » : %s", listing.uid, listing.title, evaluation.rejection)
            return evaluation
        max_age = self.settings.general.get("max_listing_age_hours")
        age = listing.age_hours()
        if not price_drop and max_age and age is not None and age > max_age:
            log.debug("Trop ancienne %s (%.0f h)", listing.uid, age)
            return evaluation
        if price_drop:
            evaluation.reasons.insert(0, f"Baisse de prix : {euros(stored.notified_price)} → "
                                         f"{euros(listing.price)}.")

        log.info("Bonne affaire : %s à %s (%s)", listing.title, euros(listing.price), listing.url)
        if self.notifier.notify(evaluation):
            self.storage.mark_notified(listing.uid, listing.price)
        return evaluation

    # -- Tournées -----------------------------------------------------------------------

    def run_cycle(self) -> CycleStats:
        stats = CycleStats()
        sources = random.sample(self.sources, len(self.sources))
        for source in sources:
            searches = random.sample(self.settings.searches, len(self.settings.searches))
            failures = 0
            for search in searches:
                try:
                    listings = source.search(search)
                except BlockedError as exc:
                    self._on_blocked(source, exc)
                    break
                except Exception as exc:  # noqa: BLE001 - une recherche ratée ne doit pas tout arrêter
                    if isinstance(exc, HTTPStatusError):
                        log.error("%s : échec de la recherche « %s » (%s)", source.name,
                                  search.query, exc)
                    else:
                        log.exception("%s : échec de la recherche « %s »", source.name,
                                      search.query)
                    stats.errors += 1
                    failures += 1
                    if failures >= MAX_CONSECUTIVE_ERRORS:
                        log.error("%s : trop d'erreurs, source ignorée jusqu'à la prochaine "
                                  "tournée (lance « python -m pc_bot diagnose »)", source.name)
                        break
                    continue
                failures = 0
                self._blocked.discard(source.name)
                stats.fetched += len(listings)
                for listing in listings:
                    evaluation = self.process(source, listing)
                    if evaluation is not None:
                        stats.analyzed += 1
                        stats.deals += evaluation.is_deal
        log.info("Tournée terminée : %d annonces lues, %d analysées, %d bonnes affaires",
                 stats.fetched, stats.analyzed, stats.deals)
        return stats

    def _on_blocked(self, source: Source, exc: BlockedError) -> None:
        log.warning("%s", exc)
        if source.name not in self._blocked:
            self._blocked.add(source.name)
            self.notifier.status(f"⚠️ {source.name} limite temporairement le bot ({exc}). "
                                 "Il reprendra automatiquement après une pause.")

    def seconds_until_awake(self) -> float:
        quiet = self.settings.general.get("quiet_hours")
        if not quiet:
            return 0
        start, end = quiet
        now = self.now()
        in_quiet = start <= now.hour < end if start < end else now.hour >= start or now.hour < end
        if not in_quiet:
            return 0
        wake = now.replace(hour=end, minute=0, second=0, microsecond=0)
        if wake <= now:
            wake += timedelta(days=1)
        return (wake - now).total_seconds() + random.uniform(0, 900)

    def run_forever(self) -> None:
        general = self.settings.general
        while True:
            pause = self.seconds_until_awake()
            if pause:
                log.info("Heures creuses : reprise dans %.0f min", pause / 60)
                self.sleep(pause)
            self.run_cycle()
            delay = general["interval_seconds"] + random.uniform(-general["jitter_seconds"],
                                                                 general["jitter_seconds"])
            delay = max(60.0, delay)
            log.info("Prochaine tournée dans %.0f s", delay)
            self.sleep(delay)


def build_bot(settings: Settings) -> Bot:
    storage = Storage(settings.general["database"])
    catalog = ComponentCatalog.load(settings.pricing.get("overrides"))
    prices = PriceEngine(storage, settings.pricing["history_days"], settings.pricing["min_samples"])
    analyzer = Analyzer(catalog, prices, settings.pricing,
                        settings.general.get("include_full_pcs", False))
    sources = []
    for name, config in settings.sources.items():
        if config.get("enabled", True) and name in SOURCE_TYPES:
            # Une source peut surcharger les réglages HTTP (ex. sources.leboncoin.http.impersonate).
            client = PoliteClient(name, **{**settings.http, **config.get("http", {})})
            sources.append(SOURCE_TYPES[name](client, config))
    return Bot(settings, sources, analyzer, storage, DiscordNotifier(settings.webhooks))
