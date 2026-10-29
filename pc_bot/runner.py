"""Boucle principale : recherche, analyse, déduplication et notification."""

from __future__ import annotations

import logging
import random
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .analyzer import Analyzer, euros
from .catalog import ComponentCatalog
from .config import Search, Settings, parse_searches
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
    outcomes: Counter[str] = field(default_factory=Counter)

    def summary(self) -> str:
        text = (f"Tournée terminée : {self.fetched} annonces lues, {self.analyzed} analysées, "
                f"{self.deals} bonnes affaires")
        if self.outcomes:
            text += " (" + ", ".join(f"{n} {label}" for label, n in self.outcomes.items()) + ")"
        return text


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
        self._cycle = 0
        self._rotation: dict[str, int] = {}

    # -- Traitement d'une annonce -------------------------------------------------------

    def process(self, source: Source, listing: Listing) -> Evaluation | None:
        stored = self.storage.get_listing(listing.uid)
        if stored and stored.price == listing.price:
            return None
        if stored and stored.notified_price is not None:
            if listing.price > stored.notified_price * PRICE_DROP_RATIO:
                self.storage.save_listing(listing, None)
                return None
            previous_price: float | None = stored.notified_price
        else:
            # Une annonce déjà vue qui baisse son prix est une nouvelle occasion, même ancienne.
            previous_price = stored.price if stored and listing.price < stored.price else None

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
        if previous_price is None and max_age and age is not None and age > max_age:
            evaluation.outcome = "trop anciennes"
            log.info("Bonne affaire non envoyée, publiée il y a %.0f h (limite %s h) : %s à %s",
                     age, max_age, listing.title, euros(listing.price))
            return evaluation
        if previous_price is not None:
            evaluation.reasons.insert(0, f"Baisse de prix : {euros(previous_price)} → "
                                         f"{euros(listing.price)}.")

        log.info("Bonne affaire : %s à %s (%s)", listing.title, euros(listing.price), listing.url)
        if self.notifier.notify(evaluation):
            evaluation.outcome = "envoyées"
            self.storage.mark_notified(listing.uid, listing.price)
        else:
            evaluation.outcome = "échecs d'envoi"
        return evaluation

    # -- Tournées -----------------------------------------------------------------------

    def searches_for(self, source: Source) -> list[Search]:
        """Recherches propres à la source (sinon générales) + liste de souhaits, prioritaire."""
        own = source.config.get("searches")
        searches = parse_searches(own) if own else list(self.settings.searches)
        searches += [Search(item.query, item.max_price, priority=True)
                     for item in self.settings.watchlist]
        return searches

    def searches_this_cycle(self, source: Source) -> list[Search]:
        """Recherches prioritaires + une part des autres, à tour de rôle (searches_per_cycle).

        Permet d'interroger souvent un site sensible sans multiplier les requêtes : les
        recherches les plus rentables passent à chaque tournée, les autres en rotation.
        """
        searches = self.searches_for(source)
        per_cycle = source.config.get("searches_per_cycle")
        if not per_cycle:
            return searches
        priority = [s for s in searches if s.priority]
        others = [s for s in searches if not s.priority]
        if not others:
            return priority
        start = self._rotation.get(source.name, 0)
        count = min(per_cycle, len(others))
        chosen = [others[(start + i) % len(others)] for i in range(count)]
        self._rotation[source.name] = (start + count) % len(others)
        return priority + chosen

    def run_cycle(self) -> CycleStats:
        stats = CycleStats()
        cycle, self._cycle = self._cycle, self._cycle + 1
        # Une source sensible (Leboncoin) n'est interrogée qu'une tournée sur N.
        sources = [source for source in self.sources
                   if cycle % max(1, source.config.get("every_n_cycles", 1)) == 0]
        for source in random.sample(sources, len(sources)):
            source_searches = self.searches_this_cycle(source)
            searches = random.sample(source_searches, len(source_searches))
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
                        if evaluation.outcome:
                            stats.outcomes[evaluation.outcome] += 1
        log.info("%s", stats.summary())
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


def watchlist_keys(catalog: ComponentCatalog, settings: Settings) -> dict[str, float]:
    """Associe chaque souhait ("rtx 5070 ti") à la clé du modèle reconnu par le catalogue."""
    keys = {}
    for item in settings.watchlist:
        classification = catalog.classify(item.query)
        if len(classification.components) != 1:
            log.warning("Liste de souhaits : « %s » ne désigne pas un modèle précis, ignoré",
                        item.query)
            continue
        keys[classification.components[0].key] = item.max_price
    return keys


def build_bot(settings: Settings) -> Bot:
    storage = Storage(settings.general["database"])
    catalog = ComponentCatalog.load(settings.pricing.get("overrides"))
    prices = PriceEngine(storage, settings.pricing["history_days"], settings.pricing["min_samples"])
    analyzer = Analyzer(catalog, prices, settings.pricing,
                        settings.general.get("include_full_pcs", False),
                        watchlist_keys(catalog, settings))
    sources = []
    for name, config in settings.sources.items():
        if config.get("enabled", True) and name in SOURCE_TYPES:
            # Une source peut surcharger les réglages HTTP (ex. sources.leboncoin.http.impersonate).
            client = PoliteClient(name, **{**settings.http, **config.get("http", {})})
            sources.append(SOURCE_TYPES[name](client, config))
    return Bot(settings, sources, analyzer, storage, DiscordNotifier(settings.webhooks))
