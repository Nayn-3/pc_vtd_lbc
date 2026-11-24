"""Boucle principale : recherche, analyse, déduplication et notification."""

from __future__ import annotations

import logging
import random
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .analyzer import MULTI_PART, Analyzer, euros
from .builds import BuildPlanner, load_builds
from .catalog import ComponentCatalog
from .config import Search, Settings, parse_searches
from .http import BlockedError, HTTPStatusError, PoliteClient
from .models import Evaluation, Listing
from .monitoring import Monitor
from .notifier import DiscordNotifier
from .pricing import PriceEngine
from .sources import Source
from .sources.leboncoin import LeboncoinSource
from .sources.vinted import VintedSource
from .storage import Storage
from .watches import CONFIG_OWNER, Watch, WatchStore, watch_matches, watch_searches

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


# Envoie une alerte personnelle à un utilisateur Discord ; renvoie True si elle est partie.
Messenger = Callable[[str, Evaluation], bool]


class Bot:
    def __init__(self, settings: Settings, sources: list[Source], analyzer: Analyzer,
                 storage: Storage, notifier: DiscordNotifier, *,
                 watch_store: WatchStore | None = None,
                 config_watches: list[Watch] | None = None,
                 messenger: Messenger | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 now: Callable[[], datetime] = datetime.now):
        self.settings = settings
        self.sources = sources
        self.analyzer = analyzer
        self.storage = storage
        self.notifier = notifier
        self.watch_store = watch_store
        self.config_watches = config_watches or []
        self.messenger = messenger
        self.sleep = sleep
        self.now = now
        self.last_stats: CycleStats | None = None
        self.last_cycle_at: datetime | None = None
        self._blocked: set[str] = set()
        self._cycle = 0
        # Crédits de la rotation pondérée, par source puis par recherche.
        self._rotation: dict[str, dict[str, float]] = {}
        self._fast_tick = 0
        self._fast_rotation = 0
        self.monitor = Monitor(settings.general.get("health") or {}, notifier.status, storage,
                               now)
        # Battement de cœur lu par le chien de garde (thread séparé) : tournée en cours et
        # heure de la dernière étape terminée.
        self.busy = False
        self.last_progress = time.time()
        self.quiet_pause = False
        self.watchdog: Any = None

    def touch(self) -> None:
        self.last_progress = time.time()

    def progress(self) -> tuple[bool, float]:
        return self.busy, self.last_progress

    def is_paused(self, name: str) -> bool:
        """Source en pause volontaire après un blocage (déjà signalé sur Discord)."""
        source = next((s for s in self.sources if s.name == name), None)
        cooldown = getattr(getattr(source, "client", None), "cooldown_remaining", 0) or 0
        return name in self._blocked or cooldown > 0

    def is_quiet(self) -> bool:
        return self.quiet_pause or self.seconds_until_awake() > 0

    @property
    def blocked_sources(self) -> set[str]:
        return set(self._blocked)

    # -- Listes de souhaits ---------------------------------------------------------------

    def all_watches(self) -> list[Watch]:
        return self.config_watches + (self.watch_store.all() if self.watch_store else [])

    def watchers_for(self, evaluation: Evaluation) -> list[Watch]:
        if not evaluation.watchable:
            return []
        key = evaluation.classification.components[0].key
        price = evaluation.listing.price
        return [w for w in self.all_watches()
                if watch_matches(w.model_key, key) and price <= w.max_price]

    def notify_watchers(self, evaluation: Evaluation, watchers: list[Watch],
                        drop_reason: str | None) -> int:
        listing = evaluation.listing
        sent = 0
        for watch in watchers:
            store = self.watch_store
            last = store.last_notified_price(listing.uid, watch.owner) if store else None
            if last is not None and listing.price > last * PRICE_DROP_RATIO:
                continue
            alert = self.analyzer.for_watch(evaluation, watch.max_price)
            if drop_reason:
                alert.reasons.insert(0, drop_reason)
            if watch.owner == CONFIG_OWNER:
                ok = self.notifier.notify(alert)
            elif self.messenger is not None:
                ok = self.messenger(watch.owner, alert)
            else:
                log.warning("Alerte pour %s non envoyée : bot Discord non configuré",
                            watch.owner_name)
                ok = False
            if ok:
                sent += 1
                log.info("Alerte souhait envoyée à %s : %s à %s", watch.owner_name,
                         listing.title, euros(listing.price))
                if store:
                    store.mark_notified(listing.uid, watch.owner, listing.price)
        return sent

    # -- Traitement d'une annonce -------------------------------------------------------

    def process(self, source: Source, listing: Listing) -> Evaluation | None:
        stored = self.storage.get_listing(listing.uid)
        if stored and stored.price == listing.price:
            return None
        if (self.storage.is_ignored(listing.source, listing.seller)
                or self.storage.is_ignored_title(listing.source, listing.title)):
            self.storage.save_listing(listing, None)
            log.debug("Annonce ou vendeur ignoré (%s) : %s", listing.seller, listing.title)
            return None
        if stored is None:
            # Même annonce republiée (souvent une arnaque) : ni alerte, ni prix enregistré.
            original = self.storage.find_repost(listing)
            if original:
                self.storage.save_listing(listing, None)
                log.info("Republication ignorée (%s reprend %s) : %s à %s", listing.uid,
                         original, listing.title, euros(listing.price))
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
        watchers = self.watchers_for(evaluation)
        if (evaluation.is_deal or watchers) and not (listing.description_checked
                                                     and listing.seller_checked):
            try:
                source.enrich(listing)
            except BlockedError as exc:
                log.info("Description non récupérée : %s", exc)
            if listing.description_checked or listing.seller_checked or listing.unavailable:
                evaluation = self.analyzer.evaluate(listing)
                watchers = self.watchers_for(evaluation)
        self.analyzer.record(evaluation)
        category = evaluation.classification.category
        components = evaluation.classification.components
        model_key = (components[0].key if category and category not in MULTI_PART and components
                     else None)
        self.storage.save_listing(listing, category.value if category else None, model_key)

        if not evaluation.is_deal and not watchers:
            log.debug("Ignorée %s « %s » : %s", listing.uid, listing.title, evaluation.rejection)
            return evaluation
        max_age = self.settings.general.get("max_listing_age_hours")
        age = listing.age_hours()
        if previous_price is None and max_age and age is not None and age > max_age:
            evaluation.outcome = "trop anciennes"
            log.info("Annonce intéressante non envoyée, publiée il y a %.0f h (limite %s h) : "
                     "%s à %s", age, max_age, listing.title, euros(listing.price))
            return evaluation
        drop_reason = None
        if previous_price is not None:
            drop_reason = f"Baisse de prix : {euros(previous_price)} → {euros(listing.price)}."

        if evaluation.is_deal:
            if drop_reason:
                evaluation.reasons.insert(0, drop_reason)
            log.info("Bonne affaire : %s à %s (%s)", listing.title, euros(listing.price),
                     listing.url)
            if self.notifier.notify(evaluation):
                evaluation.outcome = "envoyées"
                self.storage.mark_notified(listing.uid, listing.price)
            else:
                evaluation.outcome = "échecs d'envoi"
        evaluation.watch_alerts = self.notify_watchers(evaluation, watchers, drop_reason)
        return evaluation

    # -- Tournées -----------------------------------------------------------------------

    def searches_for(self, source: Source) -> list[Search]:
        """Recherches propres à la source (sinon générales) + listes de souhaits, prioritaires."""
        own = source.config.get("searches")
        searches = parse_searches(own) if own else list(self.settings.searches)
        return searches + watch_searches(self.all_watches())

    def searches_this_cycle(self, source: Source) -> list[Search]:
        """Recherches prioritaires + une part des autres, à tour de rôle (searches_per_cycle).

        Permet d'interroger souvent un site sensible sans multiplier les requêtes : les
        recherches les plus rentables passent à chaque tournée, les autres en rotation
        pondérée (``weight``) : une recherche de poids 3 revient trois fois plus souvent
        qu'une de poids 1, en restant régulièrement espacée (round-robin pondéré lissé).
        """
        searches = self.searches_for(source)
        per_cycle = source.config.get("searches_per_cycle")
        if not per_cycle:
            return searches
        priority = [s for s in searches if s.priority]
        others = [s for s in searches if not s.priority]
        # Trop de recherches prioritaires (nombreux souhaits) : l'excédent passe en rotation.
        max_priority = source.config.get("max_priority_searches")
        if max_priority is not None and len(priority) > max_priority:
            priority, others = priority[:max_priority], priority[max_priority:] + others
        if not others:
            return priority
        credits = self._rotation.setdefault(source.name, {})
        total = sum(s.weight for s in others)
        chosen: list[Search] = []
        for _ in range(min(per_cycle, len(others))):
            for s in others:
                credits[s.query] = credits.get(s.query, 0.0) + s.weight
            # Crédit le plus élevé parmi celles pas encore retenues (premier en cas d'égalité).
            pick = max((s for s in others if s not in chosen), key=lambda s: credits[s.query])
            credits[pick.query] -= total
            chosen.append(pick)
        return priority + chosen

    def run_cycle(self) -> CycleStats:
        self.busy = True
        self.touch()
        try:
            stats = self._run_cycle()
        finally:
            self.busy = False
            self.touch()
        if self.watchdog is not None:
            self.watchdog.after_cycle(stats.fetched)
        return stats

    def _run_cycle(self) -> CycleStats:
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
                self.touch()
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
                                  "tournée (lance « ./lancer.sh diagnose -b chrome »)", source.name)
                        break
                    continue
                failures = 0
                self._blocked.discard(source.name)
                if listings:
                    self.monitor.source_ok(source.name)
                stats.fetched += len(listings)
                new = 0
                for listing in listings:
                    evaluation = self.process(source, listing)
                    if evaluation is not None:
                        new += 1
                        stats.analyzed += 1
                        stats.deals += evaluation.is_deal
                        if evaluation.outcome:
                            stats.outcomes[evaluation.outcome] += 1
                        if evaluation.watch_alerts:
                            stats.outcomes["alertes perso"] += evaluation.watch_alerts
                log.info("%s « %s » : %d annonces, %d nouvelles", source.name, search.query,
                         len(listings), new)
        for source in sources:
            stats.outcomes["ventes détectées"] += self.check_sales(source)
        if not stats.outcomes["ventes détectées"]:
            del stats.outcomes["ventes détectées"]
        log.info("%s", stats.summary())
        self.last_stats, self.last_cycle_at = stats, self.now()
        self.monitor.record_cycle(stats)
        self.monitor.check_health([source.name for source in self.sources])
        self.monitor.maybe_send_report()
        return stats

    def check_sales(self, source: Source) -> int:
        """Revérifie quelques annonces suivies pour repérer celles qui sont parties."""
        limit = source.config.get("availability_checks_per_cycle", 0)
        if not limit or source.name in self._blocked:
            return 0
        gone = 0
        for uid, url in self.storage.listings_to_check(source.name, limit):
            self.touch()
            try:
                status = source.check_availability(uid.split(":", 1)[1], url)
            except BlockedError as exc:
                self._on_blocked(source, exc)
                break
            except Exception:  # noqa: BLE001 - une vérification ratée n'est pas grave
                log.debug("Vérification impossible pour %s", uid, exc_info=True)
                continue
            if status is None:
                continue
            self.storage.mark_checked(uid, status)
            if status != "active":
                gone += 1
                log.info("Annonce partie (%s) : %s", "vendue" if status == "sold" else "retirée",
                         url)
        return gone

    def _on_blocked(self, source: Source, exc: BlockedError) -> None:
        log.warning("%s", exc)
        self.monitor.record_block(source.name)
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
        log.info("Recherche lancée sur %s : la première tournée prend 2 à 3 minutes "
                 "(pauses volontaires entre les pages).", ", ".join(s.name for s in self.sources))
        names = [source.name for source in self.sources]
        self.monitor.reset(names)
        while True:
            pause = self.seconds_until_awake()
            if pause:
                log.info("Heures creuses : reprise dans %.0f min", pause / 60)
                self.quiet_pause = True
                try:
                    self.sleep(pause)
                finally:
                    self.quiet_pause = False
                self.monitor.reset(names)
            self.run_cycle()
            delay = general["interval_seconds"] + random.uniform(-general["jitter_seconds"],
                                                                 general["jitter_seconds"])
            delay = max(60.0, delay)
            log.info("Prochaine tournée dans %.0f s", delay)
            self.wait_with_fast_lane(delay)

    # -- Voie rapide des listes de souhaits ---------------------------------------------

    def wait_with_fast_lane(self, delay: float) -> None:
        """Attend ``delay`` secondes en relançant régulièrement les recherches de souhaits."""
        cfg = self.settings.general.get("watch_fast_lane") or {}
        interval = cfg.get("interval_seconds", 0)
        jitter = cfg.get("jitter_seconds", 0)
        remaining = delay
        while interval and remaining > interval + jitter and self.all_watches():
            wait = interval + random.uniform(-jitter, jitter)
            self.sleep(wait)
            remaining -= wait
            if not self.seconds_until_awake():
                self.run_watch_cycle()
        self.sleep(max(0.0, remaining))

    def run_watch_cycle(self) -> int:
        """Une passe rapide : seulement les recherches des listes de souhaits."""
        self.busy = True
        self.touch()
        try:
            return self._run_watch_cycle()
        finally:
            self.busy = False
            self.touch()

    def _run_watch_cycle(self) -> int:
        cfg = self.settings.general.get("watch_fast_lane") or {}
        searches = watch_searches(self.all_watches())
        if not searches:
            return 0
        per_tick = min(cfg.get("max_searches_per_tick", 2), len(searches))
        chosen = [searches[(self._fast_rotation + i) % len(searches)] for i in range(per_tick)]
        self._fast_rotation = (self._fast_rotation + per_tick) % len(searches)
        self._fast_tick += 1
        alerts = 0
        for source in self.sources:
            every = source.config.get("fast_lane_every", 1)
            if not every or self._fast_tick % every:
                continue
            for search in chosen:
                try:
                    listings = source.search(search)
                except BlockedError as exc:
                    self._on_blocked(source, exc)
                    break
                except Exception:  # noqa: BLE001 - la voie rapide ne doit rien interrompre
                    log.debug("Voie rapide : échec de « %s » sur %s", search.query, source.name,
                              exc_info=True)
                    continue
                for listing in listings:
                    evaluation = self.process(source, listing)
                    if evaluation is not None:
                        alerts += evaluation.watch_alerts
        if alerts:
            log.info("Voie rapide : %d alerte(s) de souhait envoyée(s)", alerts)
        return alerts


def config_watches(catalog: ComponentCatalog, settings: Settings) -> list[Watch]:
    """Souhaits de config.yaml, associés à la clé du modèle reconnu ("gpu:rtx 5070 ti")."""
    watches = []
    for item in settings.watchlist:
        classification = catalog.classify(item.query)
        if len(classification.components) != 1:
            log.warning("Liste de souhaits : « %s » ne désigne pas un modèle précis, ignoré",
                        item.query)
            continue
        watches.append(Watch(CONFIG_OWNER, "config.yaml", item.query,
                             classification.components[0].key, item.max_price))
    return watches


def build_bot(settings: Settings) -> Bot:
    storage = Storage(settings.general["database"])
    catalog = ComponentCatalog.load(settings.pricing.get("overrides"))
    prices = PriceEngine(storage, settings.pricing["history_days"], settings.pricing["min_samples"],
                         settings.pricing.get("min_sales", 3),
                         settings.pricing.get("recent_days", 14))
    analyzer = Analyzer(catalog, prices, settings.pricing,
                        settings.general.get("include_full_pcs", False))
    analyzer.build_parts = BuildPlanner(catalog, prices).parts_index(load_builds(settings.builds))
    sources = []
    for name, config in settings.sources.items():
        if config.get("enabled", True) and name in SOURCE_TYPES:
            # Une source peut surcharger les réglages HTTP (ex. sources.leboncoin.http.impersonate).
            client = PoliteClient(name, **{**settings.http, **config.get("http", {})})
            sources.append(SOURCE_TYPES[name](client, config))
    notifier = DiscordNotifier(settings.webhooks, channels=settings.discord.get("channels"),
                               routes=settings.discord.get("routes"))
    return Bot(settings, sources, analyzer, storage, notifier,
               watch_store=WatchStore(settings.general["database"]),
               config_watches=config_watches(catalog, settings))
