"""Ligne de commande : python -m pc_bot <commande>."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import statistics
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .analyzer import Analyzer, euros, percent
from .catalog import ComponentCatalog
from .config import Settings, load_settings
from .models import Category, Listing
from .notifier import DiscordNotifier
from .pricing import PriceEngine
from .runner import build_bot
from .storage import Storage

# Annonces fictives utilisées par la commande test-discord.
SAMPLES = {
    Category.GPU: ("MSI RTX 3070 Gaming X Trio 8Go", 180),
    Category.CPU: ("AMD Ryzen 7 5800X3D", 140),
    Category.MOTHERBOARD: ("MSI MAG B650 Tomahawk WiFi", 55),
    Category.RAM: ("Corsair Vengeance DDR5 32Go (2x16) 6000MHz", 100),
    Category.SSD: ("Samsung 980 Pro SSD NVMe 2To", 80),
    Category.PSU: ("Alimentation Corsair RM850x 80+ Gold", 40),
    Category.COOLING: ("Watercooling Arctic Liquid Freezer III 360", 30),
    Category.CASE: ("Boîtier Lian Li O11 Dynamic EVO", 55),
    Category.KIT: ("Kit Ryzen 5 7600 + B650 + 32Go DDR5", 280),
    Category.PC: ("PC Gamer Ryzen 5 5600 RTX 3070 16Go DDR4 SSD 1To", 420),
}


def setup_logging(settings: Settings, verbose: bool) -> None:
    # La console Windows ne sait pas toujours afficher les emojis des titres d'annonces.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    log_file = settings.general.get("log_file")
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(log_file, maxBytes=2_000_000, backupCount=3,
                                            encoding="utf-8"))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)-7s %(name)s : %(message)s")
    logging.getLogger("curl_cffi").setLevel(logging.WARNING)
    # discord.py prévient que la voix n'est pas installée : inutile ici.
    logging.getLogger("discord").setLevel(logging.ERROR)


def _offline_analyzer(settings: Settings) -> Analyzer:
    catalog = ComponentCatalog.load(settings.pricing.get("overrides"))
    engine = PriceEngine(Storage(":memory:"), settings.pricing["history_days"],
                         settings.pricing["min_samples"])
    return Analyzer(catalog, engine, settings.pricing, settings.general.get("include_full_pcs"))


def keep_awake() -> bool:
    """Empêche la mise en veille tant que le bot tourne.

    macOS : ``caffeinate -i -w <pid>`` s'arrête tout seul avec le bot, même lancé sans
    ``lancer.sh`` (le capot fermé sur batterie endort quand même le Mac).
    Windows : SetThreadExecutionState, activé par ``lancer.bat`` (PC_BOT_KEEP_AWAKE).
    """
    if sys.platform == "darwin":
        caffeinate = shutil.which("caffeinate")
        if not caffeinate:
            return False
        # Après un redémarrage (même processus, relancé par execv), le caffeinate déjà
        # attaché à ce pid suffit : on n'en empile pas un par nuit.
        if os.environ.get("PC_BOT_CAFFEINATED") != str(os.getpid()):
            subprocess.Popen([caffeinate, "-i", "-w", str(os.getpid())],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            os.environ["PC_BOT_CAFFEINATED"] = str(os.getpid())
        return True
    if sys.platform != "win32" or not os.environ.get("PC_BOT_KEEP_AWAKE"):
        return False
    import ctypes

    es_continuous, es_system_required = 0x80000000, 0x00000001
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(  # type: ignore[attr-defined]
        es_continuous | es_system_required))


def cmd_backup(settings: Settings, args: argparse.Namespace) -> int:
    """Zip de .env, config/config.yaml et de la base (copie cohérente, même bot en marche)."""
    import sqlite3
    import tempfile
    import zipfile

    target = Path(args.fichier or f"sauvegarde-pc-bot-{datetime.now():%Y%m%d-%H%M}.zip")
    database = Path(settings.general["database"])
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in (Path(".env"), Path("config/config.yaml")):
            if path.exists():
                archive.write(path, path.as_posix())
                print(f"+ {path}")
        if database.exists():
            with tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / database.name
                source, dest = sqlite3.connect(database), sqlite3.connect(copy)
                with dest:
                    source.backup(dest)
                source.close()
                dest.close()
                # Rangée comme dans le dossier du bot, pour une restauration par simple dézip.
                name = f"data/{database.name}" if database.is_absolute() else database.as_posix()
                archive.write(copy, name)
            print(f"+ {database}")
    print(f"\nSauvegarde créée : {target.resolve()}")
    print("Elle contient tes secrets (.env) : garde-la privée, ne la mets pas sur GitHub.")
    return 0


def cmd_run(settings: Settings, args: argparse.Namespace) -> int:
    from .restart import (
        RESTARTED_ENV,
        Restarter,
        RestartRequested,
        force_restart,
        parse_time,
        restart_process,
    )
    from .watchdog import Watchdog

    if keep_awake():
        logging.info("Mise en veille désactivée tant que le bot tourne.")
    restarted = bool(os.environ.pop(RESTARTED_ENV, None))
    restarter = Restarter(parse_time(settings.general.get("restart_time")))
    bot = build_bot(settings)
    bot.sleep = restarter.sleep
    discord_bot = None
    if settings.discord.get("token"):
        from .discord_bot import DiscordBot, describe_status

        discord_bot = DiscordBot(settings, lambda watches: describe_status(bot, watches),
                                 on_restart=restarter.request)
        # Quelques secondes pour se connecter, afin que le message de démarrage parte dans
        # #bot-status ; sinon la connexion se termine en arrière-plan.
        if not discord_bot.start(timeout=15):
            logging.info("Connexion du bot Discord en cours (en parallèle de la recherche)...")
        bot.messenger = discord_bot.send_alert
        bot.notifier.channel_sender = discord_bot.send_to_channel
    if not bot.sources:
        print("Aucune source activée dans la configuration.")
        return 1
    if not settings.webhooks:
        logging.warning("Aucun webhook Discord configuré : les affaires seront seulement "
                        "affichées dans la console.")
    watchdog = Watchdog(settings.general.get("watchdog") or {}, monitor=bot.monitor,
                        storage=bot.storage, status=bot.notifier.status,
                        sources=[s.name for s in bot.sources], progress=bot.progress,
                        is_quiet=bot.is_quiet, is_paused=bot.is_paused,
                        restart=force_restart, on_wake=bot.touch)
    restart = False
    try:
        if args.command == "once":
            bot.run_cycle()
        else:
            names = ", ".join(s.name for s in bot.sources)
            state = "redémarré" if restarted else "démarré"
            auto_reason = watchdog.pending_reason() if restarted else None
            if auto_reason:
                state = f"redémarré automatiquement après une panne ({auto_reason})"
            next_restart = (f" Prochain redémarrage : {restarter.deadline:%d/%m à %H:%M}."
                            if restarter.deadline else "")
            bot.notifier.status(f"✅ PC Bot {state} ({names}, {len(settings.searches)} "
                                f"recherches).{next_restart}")
            bot.watchdog = watchdog
            watchdog.start()
            bot.run_forever()
    except RestartRequested as exc:
        logging.info("%s", exc.reason)
        bot.notifier.status(f"🔄 {exc.reason} : le bot redémarre, il revient dans quelques "
                            "secondes.")
        restart = True
    except KeyboardInterrupt:
        logging.info("Arrêt demandé, à bientôt !")
    finally:
        watchdog.stop()
        if discord_bot:
            discord_bot.stop()
        bot.storage.close()
        if not restart:
            logging.info("Bot arrêté.")
    return restart_process() if restart else 0


def cmd_test_discord(settings: Settings, args: argparse.Namespace) -> int:
    if not settings.webhooks:
        print("Aucun webhook trouvé : remplis le fichier .env (voir .env.example).")
        return 1
    analyzer = _offline_analyzer(settings)
    notifier = DiscordNotifier(settings.webhooks)
    ok = True
    for category, (title, price) in SAMPLES.items():
        listing = Listing("vinted", f"test-{category.value}", f"[TEST] {title}", price,
                          "https://www.vinted.fr", "Testé et fonctionnel, facture disponible.",
                          published_at=datetime.now(UTC))
        evaluation = analyzer.evaluate(listing)
        if not evaluation.is_deal:
            print(f"{category.label} : exemple non retenu ({evaluation.rejection})")
            continue
        sent = notifier.notify(evaluation)
        ok &= sent
        target = "salon dédié" if category.value in settings.webhooks else "salon par défaut"
        print(f"{category.label} : {'envoyé' if sent else 'ÉCHEC'} ({target})")
    return 0 if ok else 1


def cmd_analyze(settings: Settings, args: argparse.Namespace) -> int:
    storage = Storage(settings.general["database"])
    engine = PriceEngine(storage, settings.pricing["history_days"],
                         settings.pricing["min_samples"])
    analyzer = Analyzer(ComponentCatalog.load(settings.pricing.get("overrides")), engine,
                        settings.pricing, settings.general.get("include_full_pcs"))
    listing = Listing("manuel", "0", args.title, args.price, "-", args.description or "")
    ev = analyzer.evaluate(listing)
    cls = ev.classification
    print(f"Catégorie : {cls.category.label if cls.category else '-'}")
    print(f"Composants : {cls.label or '-'}")
    if ev.condition:
        print(f"État : {ev.condition.label} {ev.condition.issues or ''}")
    if ev.reference:
        print(f"Référence : {euros(ev.reference.value)} ({ev.reference.source})")
        print(f"Remise : {percent(ev.discount or 0)}")
    print(f"Bonne affaire : {'OUI' if ev.is_deal else 'non'}"
          + (f" ({ev.rejection})" if ev.rejection else ""))
    for reason in ev.reasons:
        print(f"  + {reason}")
    for warning in ev.warnings:
        print(f"  ! {warning}")
    storage.close()
    return 0


def cmd_prices(settings: Settings, args: argparse.Namespace) -> int:
    storage = Storage(settings.general["database"])
    since = datetime.now(UTC) - timedelta(days=settings.pricing["history_days"])
    models = storage.models_since(since)
    if not models:
        print("Pas encore d'historique : laisse tourner le bot quelques heures.")
    for key, prices in sorted(models.items(), key=lambda item: -len(item[1])):
        line = (f"{key:32} {len(prices):4d} annonces  médiane {euros(statistics.median(prices)):>8}"
                f"  min {euros(min(prices)):>8}")
        sales = storage.sales_since(key, since)
        if sales:
            sold = statistics.median(s.price for s in sales)
            days = statistics.median(s.days_on_market for s in sales)
            line += f"  | {len(sales)} parties à {euros(sold)} en ~{days:.0f} j"
        print(line)
    storage.close()
    return 0


def cmd_builds(settings: Settings, args: argparse.Namespace) -> int:
    from .builds import BuildPlanner, load_builds

    storage = Storage(settings.general["database"])
    catalog = ComponentCatalog.load(settings.pricing.get("overrides"))
    prices = PriceEngine(storage, settings.pricing["history_days"],
                         settings.pricing["min_samples"], settings.pricing.get("min_sales", 3))
    text = BuildPlanner(catalog, prices).overview(load_builds(settings.builds))
    print(text.replace("**", ""))
    storage.close()
    return 0


def cmd_clean_history(settings: Settings, args: argparse.Namespace) -> int:
    from .pricing import stale_observations

    storage = Storage(settings.general["database"])
    catalog = ComponentCatalog.load(settings.pricing.get("overrides"))
    stale = stale_observations(storage, catalog)
    moved = 0
    for uid, key, price, title, reason, new_key in stale:
        action = f"-> {new_key}" if new_key else "supprimé"
        print(f"{key:24} {euros(price):>8}  {title.splitlines()[0][:55]:55}  {action} ({reason})")
        moved += new_key is not None
        if args.dry_run:
            continue
        if new_key:
            storage.rekey_observation(uid, key, new_key)
        else:
            storage.delete_observation(uid, key)
    storage.close()
    prefix = "Simulation : " if args.dry_run else ""
    print(f"\n{prefix}{len(stale) - moved} prix supprimés, {moved} rattachés au bon modèle.")
    return 0


def cmd_diagnose(settings: Settings, args: argparse.Namespace) -> int:
    from .diagnose import run_diagnostic

    print("Test de l'accès à Vinted et Leboncoin (environ 1 minute)...\n")
    run_diagnostic(settings.http.get("proxy"), impersonations=args.browsers)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pc_bot", description=__doc__)
    parser.add_argument("-c", "--config", help="chemin du fichier YAML (config/config.yaml)")
    parser.add_argument("-v", "--verbose", action="store_true", help="logs détaillés")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="surveille en continu (par défaut)")
    sub.add_parser("once", help="lance une seule tournée de recherche")
    sub.add_parser("test-discord", help="envoie une fiche d'exemple dans chaque salon")
    analyze = sub.add_parser("analyze", help="analyse un titre d'annonce à la main")
    analyze.add_argument("title")
    analyze.add_argument("price", type=float)
    analyze.add_argument("-d", "--description")
    sub.add_parser("prices", help="affiche l'historique des prix observés")
    sub.add_parser("builds", help="coût et marge des configurations de PC (section builds)")
    backup = sub.add_parser("sauvegarde",
                            help="zip de .env, de la configuration et de la base de données")
    backup.add_argument("fichier", nargs="?", help="nom du zip (daté par défaut)")
    clean = sub.add_parser("clean-history",
                           help="retire de l'historique les prix mal classés autrefois")
    clean.add_argument("-n", "--dry-run", action="store_true",
                       help="affiche ce qui serait supprimé sans rien modifier")
    diagnose = sub.add_parser("diagnose", help="teste l'accès à Vinted et Leboncoin")
    diagnose.add_argument("-b", "--browsers", nargs="+",
                          help="empreintes à tester (défaut : chrome safari firefox edge)")
    args = parser.parse_args(argv)
    args.command = args.command or "run"

    settings = load_settings(args.config)
    setup_logging(settings, args.verbose)
    commands = {"run": cmd_run, "once": cmd_run, "test-discord": cmd_test_discord,
                "analyze": cmd_analyze, "prices": cmd_prices, "diagnose": cmd_diagnose,
                "sauvegarde": cmd_backup, "builds": cmd_builds,
                "clean-history": cmd_clean_history}
    try:
        return commands[args.command](settings, args)
    except BrokenPipeError:
        # Sortie coupée par un « | head » : rien d'anormal.
        sys.stderr.close()
        return 0
