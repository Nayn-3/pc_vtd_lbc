"""Bot Discord : commandes /souhait, /prix, /statut et alertes personnelles en message privé.

Le bot tourne dans son propre thread (boucle asyncio) à côté de la boucle de recherche,
qui lui confie les alertes via ``send_alert``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Callable, Iterable
from typing import Any

import certifi
import discord
from discord import app_commands

from .analyzer import Analyzer
from .catalog import ComponentCatalog
from .config import Settings
from .models import CATEGORY_LABELS, Category, Evaluation
from .notifier import build_embed
from .pricing import PriceEngine
from .storage import Storage
from .watches import Watch, WatchError, WatchService, WatchStore, build_test_alert

log = logging.getLogger(__name__)


def resolve_channel(channels: Iterable[Any], ref: str) -> Any | None:
    """Salon désigné par son identifiant numérique ou son nom (« #gpu », « carte-mere »)."""
    ref = str(ref).strip().lstrip("#")
    for channel in channels:
        if ref.isdigit() and channel.id == int(ref):
            return channel
        if not ref.isdigit() and channel.name.lower() == ref.lower():
            return channel
    return None


def channel_labels(config: dict[str, Any]) -> list[tuple[str, str]]:
    """(usage, salon) pour chaque salon configuré : catégories, souhaits, défaut, règles."""
    labels = {c.value: CATEGORY_LABELS[c] for c in Category}
    labels.update({"watch": "Liste de souhaits (config.yaml)", "default": "État du bot / défaut"})
    rows = [(labels.get(key, key), str(ref)) for key, ref in (config.get("channels") or {}).items()
            if ref]
    for rule in config.get("routes") or []:
        conditions = ", ".join(f"{k}={v}" for k, v in rule.items() if k != "channel")
        rows.append((f"Règle ({conditions})", str(rule.get("channel"))))
    return rows


def to_discord_embed(evaluation: Evaluation) -> discord.Embed:
    return discord.Embed.from_dict(build_embed(evaluation))


class DiscordBot:
    def __init__(self, settings: Settings, status: Callable[[list[Watch]], str]):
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

    # -- Publication dans les salons (appelée depuis la boucle de recherche) ----------------

    def text_channels(self) -> list[Any]:
        guilds = self.client.guilds
        if self.guild_id:
            guilds = [g for g in guilds if g.id == self.guild_id] or guilds
        return [channel for guild in guilds for channel in guild.text_channels]

    def send_to_channel(self, ref: str, embed: dict[str, Any] | None,
                        content: str | None) -> bool:
        if not self._ready.is_set() or self._loop is None:
            return False
        channel = resolve_channel(self.text_channels(), ref)
        if channel is None:
            log.warning("Salon « %s » introuvable sur le serveur : webhook de secours utilisé",
                        ref)
            return False
        future = asyncio.run_coroutine_threadsafe(
            channel.send(content=content,
                         embed=discord.Embed.from_dict(embed) if embed else None),
            self._loop,
        )
        try:
            future.result(30)
            return True
        except Exception as exc:  # noqa: BLE001 - le webhook prend le relais
            log.warning("Envoi impossible dans #%s (%s) : webhook de secours utilisé",
                        channel.name, exc)
            return False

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
        self._register_channel_commands(reply)

        @self.tree.command(name="leaderboard", description="Modèles les plus vus et leurs prix")
        @app_commands.describe(categorie="filtrer une catégorie", nombre="nombre de lignes",
                               public="afficher la réponse à tout le salon")
        @app_commands.choices(categorie=[
            app_commands.Choice(name=CATEGORY_LABELS[c], value=c.value)
            for c in Category if c not in (Category.KIT, Category.PC)
        ])
        async def leaderboard(interaction: discord.Interaction,
                         categorie: app_commands.Choice[str] | None = None,
                         nombre: app_commands.Range[int, 1, 30] = 15,
                         public: bool = False) -> None:
            text = self._service.market_overview(categorie.value if categorie else None, nombre)
            await interaction.response.send_message(text, ephemeral=not public)

        @self.tree.command(name="ignorer",
                           description="Ignorer le vendeur d'une annonce (arnaque, spam)")
        @app_commands.describe(lien="lien de l'annonce Vinted ou Leboncoin")
        async def ignorer(interaction: discord.Interaction, lien: str) -> None:
            await reply(interaction, lambda: self._service.ignore_from_url(lien))

        @self.tree.command(name="prix", description="Prix observés pour un modèle")
        @app_commands.describe(modele="ex. rtx 3070, ddr4 16go, b550")
        async def prix(interaction: discord.Interaction, modele: str) -> None:
            await reply(interaction, lambda: self._service.price_info(modele))

        @self.tree.command(name="statut", description="État du bot de recherche")
        async def statut(interaction: discord.Interaction) -> None:
            # Souhaits lus avec la connexion SQLite de ce thread (pas celle de la recherche).
            await reply(interaction, lambda: self.status(self._service.store.all()))

    def describe_channels(self) -> str:
        channels = self.text_channels()
        lines = ["**Salons des alertes** :"]
        for usage, ref in channel_labels(self.settings.discord):
            found = resolve_channel(channels, ref)
            lines.append(f"{'✅' if found else '❌'} {usage} → #{ref.lstrip('#')}"
                         + ("" if found else " (introuvable)"))
        if self.settings.webhooks:
            lines.append(f"Webhooks de secours configurés : {len(self.settings.webhooks)}.")
        return "\n".join(lines)

    def _register_channel_commands(self, reply: Callable[..., Any]) -> None:
        salons = app_commands.Group(
            name="salons", description="Salons où le bot publie les alertes",
            default_permissions=discord.Permissions(manage_channels=True),
        )

        @salons.command(name="liste", description="Voir quel salon reçoit quelle catégorie")
        async def liste(interaction: discord.Interaction) -> None:
            await reply(interaction, self.describe_channels)

        @salons.command(name="creer", description="Créer les salons manquants")
        async def creer(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True)
            guild = interaction.guild
            if guild is None:
                await interaction.followup.send("À utiliser sur le serveur.", ephemeral=True)
                return
            existing = list(guild.text_channels)
            # Les nouveaux salons rejoignent la catégorie Discord des salons existants.
            refs = [ref for _, ref in channel_labels(self.settings.discord)]
            parent = next((c.category for c in existing
                           if c.category and any(resolve_channel([c], ref) for ref in refs)),
                          None)
            created, missing = [], []
            for _, ref in channel_labels(self.settings.discord):
                name = ref.lstrip("#")
                if name.isdigit() or resolve_channel(existing, name) or name in created:
                    continue
                try:
                    channel = await guild.create_text_channel(name, category=parent)
                    existing.append(channel)
                    created.append(name)
                except discord.Forbidden:
                    missing.append(name)
            message = (f"✅ Salons créés : {', '.join('#' + n for n in created)}." if created
                       else "Tous les salons existent déjà.")
            if missing:
                message += (f"\n❌ Impossible de créer {', '.join('#' + n for n in missing)} : "
                            "donne au bot la permission « Gérer les salons ».")
            await interaction.followup.send(message, ephemeral=True)

        @salons.command(name="test", description="Publier un message de test dans chaque salon")
        async def test(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True)
            channels = self.text_channels()
            results = []
            for usage, ref in channel_labels(self.settings.discord):
                channel = resolve_channel(channels, ref)
                if channel is None:
                    results.append(f"❌ {usage} → #{ref} introuvable")
                    continue
                try:
                    await channel.send(f"🧪 Test : ce salon reçoit « {usage} ».")
                    results.append(f"✅ {usage} → #{channel.name}")
                except discord.HTTPException as exc:
                    results.append(f"❌ {usage} → #{channel.name} : {exc.text[:80]}")
            await interaction.followup.send("\n".join(results), ephemeral=True)

        self.tree.add_command(salons)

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


def describe_status(bot: Any, user_watches: list[Watch]) -> str:
    """Résumé pour /statut. Les souhaits Discord sont fournis par le thread du bot Discord :
    la connexion SQLite de la boucle de recherche ne peut pas être utilisée depuis ce thread.
    """
    lines = ["**PC Bot** — sources : " + ", ".join(s.name for s in bot.sources)]
    if bot.last_cycle_at:
        lines.append(f"Dernière tournée : {bot.last_cycle_at:%H:%M} — {bot.last_stats.summary()}")
    else:
        lines.append("Première tournée en cours…")
    if bot.blocked_sources:
        lines.append("⚠️ En pause (blocage) : " + ", ".join(sorted(bot.blocked_sources)))
    watches = list(bot.config_watches) + list(user_watches)
    users = {w.owner for w in watches}
    lines.append(f"Listes de souhaits : {len(watches)} souhait(s) pour {len(users)} personne(s).")
    return "\n".join(lines)
