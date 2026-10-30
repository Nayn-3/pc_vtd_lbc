"""Bot Discord : commandes /souhait, /prix, /statut et alertes personnelles en message privé.

Le bot tourne dans son propre thread (boucle asyncio) à côté de la boucle de recherche,
qui lui confie les alertes via ``send_alert``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Callable
from typing import Any

import certifi
import discord
from discord import app_commands

from .analyzer import Analyzer
from .catalog import ComponentCatalog
from .config import Settings
from .models import Evaluation
from .notifier import build_embed
from .pricing import PriceEngine
from .storage import Storage
from .watches import WatchError, WatchService, WatchStore, build_test_alert

log = logging.getLogger(__name__)


def to_discord_embed(evaluation: Evaluation) -> discord.Embed:
    return discord.Embed.from_dict(build_embed(evaluation))


class DiscordBot:
    def __init__(self, settings: Settings, status: Callable[[], str]):
        config = settings.discord
        self.settings = settings
        self.token: str = config["token"]
        self.guild_id: int | None = config.get("guild_id")
        self.fallback_channel_id: int | None = config.get("watch_channel_id")
        self.status = status
        self.client = discord.Client(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self.client)
        self.service: WatchService | None = None
        self.analyzer: Analyzer | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._register_events()
        self._register_commands()

    # -- Cycle de vie -------------------------------------------------------------------

    def start(self, timeout: float = 60) -> bool:
        """Démarre le bot dans un thread ; renvoie True s'il est connecté dans ``timeout``."""
        thread = threading.Thread(target=self._run, name="discord-bot", daemon=True)
        thread.start()
        waited = 0.0
        while waited < timeout and thread.is_alive():
            if self._ready.wait(0.5):
                return True
            waited += 0.5
        return self._ready.is_set()

    def _run(self) -> None:
        # Le Python de python.org sous macOS n'a pas de certificats racine par défaut
        # (CERTIFICATE_VERIFY_FAILED) : on utilise ceux de certifi.
        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        # Connexions SQLite propres à ce thread.
        database = self.settings.general["database"]
        prices = PriceEngine(Storage(database), self.settings.pricing["history_days"],
                             self.settings.pricing["min_samples"])
        catalog = ComponentCatalog.load(self.settings.pricing.get("overrides"))
        self.analyzer = Analyzer(catalog, prices, self.settings.pricing)
        self.service = WatchService(
            WatchStore(database), catalog, prices,
            max_per_user=self.settings.discord.get("max_watches_per_user", 3),
            max_models=self.settings.discord.get("max_watch_models", 8),
        )
        try:
            self._loop.run_until_complete(self.client.start(self.token))
        except discord.LoginFailure:
            log.error("Jeton DISCORD_BOT_TOKEN refusé par Discord : vérifie le fichier .env")
        except (OSError, discord.DiscordException) as exc:
            log.error("Connexion à Discord impossible : %s", exc)
        except Exception:  # noqa: BLE001 - le bot Discord ne doit pas arrêter la recherche
            log.exception("Le bot Discord s'est arrêté")
        finally:
            if not self.client.is_closed():
                self._loop.run_until_complete(self.client.close())

    def stop(self, timeout: float = 5) -> None:
        """Ferme la connexion à Discord ; un second Ctrl + C abrège l'attente sans erreur."""
        if not (self._loop and self._loop.is_running()):
            return
        log.info("Fermeture de la connexion Discord...")
        future = asyncio.run_coroutine_threadsafe(self.client.close(), self._loop)
        try:
            future.result(timeout)
        except (Exception, KeyboardInterrupt):  # noqa: BLE001
            pass
        finally:
            # Tâches de fermeture encore en cours à la sortie du programme : sans gravité.
            logging.getLogger("asyncio").setLevel(logging.CRITICAL)

    # -- Alertes (appelées depuis la boucle de recherche) ------------------------------------

    def send_alert(self, owner: str, evaluation: Evaluation) -> bool:
        if not self._ready.is_set() or self._loop is None:
            log.warning("Bot Discord pas encore connecté : alerte pour %s non envoyée", owner)
            return False
        future = asyncio.run_coroutine_threadsafe(
            self._send_alert(int(owner), to_discord_embed(evaluation)), self._loop
        )
        try:
            return future.result(30)
        except Exception:  # noqa: BLE001
            log.exception("Échec de l'envoi de l'alerte à %s", owner)
            return False

    async def _send_alert(self, user_id: int, embed: discord.Embed) -> bool:
        try:
            user = self.client.get_user(user_id) or await self.client.fetch_user(user_id)
            await user.send(embed=embed)
            return True
        except discord.HTTPException as exc:
            log.info("Message privé impossible pour %s (HTTP %s, code %s : %s), essai dans le "
                     "salon", user_id, exc.status, exc.code, exc.text)
        if not self.fallback_channel_id:
            return False
        channel = (self.client.get_channel(self.fallback_channel_id)
                   or await self.client.fetch_channel(self.fallback_channel_id))
        await channel.send(  # type: ignore[union-attr]
            content=f"<@{user_id}> une annonce correspond à ta liste de souhaits :",
            embed=embed, allowed_mentions=discord.AllowedMentions(users=True),
        )
        return True

    # -- Événements et commandes ----------------------------------------------------------

    def _register_events(self) -> None:
        @self.client.event
        async def setup_hook() -> None:
            # Sur un serveur précis, les commandes apparaissent immédiatement ; en global,
            # Discord peut mettre jusqu'à une heure à les afficher.
            try:
                if self.guild_id:
                    guild = discord.Object(id=self.guild_id)
                    self.tree.copy_global_to(guild=guild)
                    await self.tree.sync(guild=guild)
                else:
                    await self.tree.sync()
            except discord.Forbidden:
                # Le bot reste connecté (messages privés) même sans commandes.
                log.error(
                    "Discord refuse d'enregistrer les commandes sur le serveur %s (Missing "
                    "Access). Réinvite le bot avec les scopes « bot » ET "
                    "« applications.commands » (OAuth2 > URL Generator), et vérifie que "
                    "DISCORD_GUILD_ID est l'identifiant du serveur (clic droit sur l'icône "
                    "du serveur > Copier l'identifiant du serveur).", self.guild_id)

        @self.client.event
        async def on_ready() -> None:
            log.info("Bot Discord connecté en tant que %s", self.client.user)
            self._ready.set()

    def _register_commands(self) -> None:
        group = app_commands.Group(name="souhait", description="Ta liste de souhaits")

        async def reply(interaction: discord.Interaction, action: Callable[[], str]) -> None:
            try:
                message = action()
            except WatchError as exc:
                message = f"❌ {exc}"
            await interaction.response.send_message(message, ephemeral=True)

        @group.command(name="ajouter", description="Être alerté pour un modèle sous un prix")
        @app_commands.describe(modele="ex. rtx 5070 ti, ryzen 7 7800x3d, b650",
                               prix_max="prix maximum en euros")
        async def ajouter(interaction: discord.Interaction, modele: str,
                          prix_max: app_commands.Range[int, 1, 10000]) -> None:
            user = interaction.user
            await reply(interaction, lambda: self._service.add(
                str(user.id), user.display_name, modele, prix_max))

        @group.command(name="liste", description="Voir ta liste de souhaits")
        async def liste(interaction: discord.Interaction) -> None:
            await reply(interaction, lambda: self._service.describe(str(interaction.user.id)))

        @group.command(name="retirer", description="Retirer un modèle de ta liste")
        @app_commands.describe(modele="modèle à retirer")
        async def retirer(interaction: discord.Interaction, modele: str) -> None:
            await reply(interaction, lambda: self._service.remove(str(interaction.user.id),
                                                                   modele))

        @group.command(name="test", description="Recevoir une alerte de test en message privé")
        async def test(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True)
            assert self.analyzer is not None
            watches = self._service.store.for_owner(str(interaction.user.id))
            alert = build_test_alert(self.analyzer, watches[0] if watches else None)
            try:
                await interaction.user.send(embed=to_discord_embed(alert))
                message = "✅ Alerte de test envoyée en message privé."
            except discord.HTTPException as exc:
                log.warning("Message privé de test refusé pour %s : HTTP %s, code %s, %s",
                            interaction.user, exc.status, exc.code, exc.text)
                message = dm_error_message(exc)
            await interaction.followup.send(message, ephemeral=True)

        @retirer.autocomplete("modele")
        async def retirer_choices(interaction: discord.Interaction,
                                  current: str) -> list[app_commands.Choice[str]]:
            watches = self._service.store.for_owner(str(interaction.user.id))
            return [app_commands.Choice(name=w.query, value=w.query) for w in watches
                    if current.lower() in w.query.lower()][:25]

        self.tree.add_command(group)

        @self.tree.command(name="prix", description="Prix observés pour un modèle")
        @app_commands.describe(modele="ex. rtx 3070, ddr4 16go, b550")
        async def prix(interaction: discord.Interaction, modele: str) -> None:
            await reply(interaction, lambda: self._service.price_info(modele))

        @self.tree.command(name="statut", description="État du bot de recherche")
        async def statut(interaction: discord.Interaction) -> None:
            await reply(interaction, self.status)

    @property
    def _service(self) -> WatchService:
        assert self.service is not None
        return self.service


# Codes d'erreur Discord pour les messages privés.
DM_CLOSED = 50007  # « Cannot send messages to this user » : messages privés fermés
NO_MUTUAL_GUILD = 50278  # le bot n'est pas membre d'un serveur commun


def dm_error_message(exc: discord.HTTPException) -> str:
    if exc.code == DM_CLOSED:
        return ("❌ Discord refuse que le bot t'écrive en privé (code 50007). Vérifie les deux "
                "réglages : **Paramètres utilisateur → Contenu et social → Messages privés** "
                "(autoriser les membres des serveurs), et **clic droit sur le serveur → "
                "Paramètres de confidentialité → Messages privés**. Vérifie aussi que tu n'as "
                "pas bloqué le bot.")
    if exc.code == NO_MUTUAL_GUILD:
        return ("❌ Le bot n'est pas **membre** du serveur (code 50278) : il a été autorisé "
                "pour les commandes seulement. Sur discord.com/developers/applications → ton "
                "application → **Installation**, mets les scopes **bot** et "
                "**applications.commands** (permissions View Channels, Send Messages, Embed "
                "Links), enregistre, puis ouvre l'**Install Link** et ajoute-le à ton serveur. "
                "Il doit ensuite apparaître dans la liste des membres.")
    return (f"❌ Erreur Discord inattendue (HTTP {exc.status}, code {exc.code}) : "
            f"{exc.text[:300]}\nTransmets ce message pour correction.")


def discord_enabled(settings: Settings) -> bool:
    return bool(settings.discord.get("token"))


def describe_status(bot: Any) -> str:
    """Résumé pour /statut à partir de l'objet Bot de la boucle de recherche."""
    lines = ["**PC Bot** — sources : " + ", ".join(s.name for s in bot.sources)]
    if bot.last_cycle_at:
        lines.append(f"Dernière tournée : {bot.last_cycle_at:%H:%M} — {bot.last_stats.summary()}")
    else:
        lines.append("Première tournée en cours…")
    if bot.blocked_sources:
        lines.append("⚠️ En pause (blocage) : " + ", ".join(sorted(bot.blocked_sources)))
    watches = bot.all_watches()
    users = {w.owner for w in watches}
    lines.append(f"Listes de souhaits : {len(watches)} souhait(s) pour {len(users)} personne(s).")
    return "\n".join(lines)
