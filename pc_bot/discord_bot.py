"""Bot Discord : commandes /souhait, /prix, /statut et alertes personnelles en message privé.

Le bot tourne dans son propre thread (boucle asyncio) à côté de la boucle de recherche,
qui lui confie les alertes via ``send_alert``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from collections.abc import Callable, Iterable
from typing import Any

import certifi
import discord
from discord import app_commands

from .analyzer import Analyzer
from .builds import Build, BuildError, BuildPlanner, load_builds, parse_parts
from .catalog import ComponentCatalog
from .config import Settings
from .inventory import Inventory, InventoryError, InventoryService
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
    def __init__(self, settings: Settings, status: Callable[[list[Watch]], str],
                 on_restart: Callable[[str], None] | None = None):
        config = settings.discord
        self.settings = settings
        self.token: str = config["token"]
        self.guild_id: int | None = config.get("guild_id")
        self.fallback_channel_id: int | None = config.get("watch_channel_id")
        self.status = status
        self.on_restart = on_restart
        self.client = discord.Client(intents=discord.Intents.default())
        self.client.pc_bot = self  # type: ignore[attr-defined]  (boutons persistants)
        self.tree = app_commands.CommandTree(self.client)
        self.service: WatchService | None = None
        self.inventory: InventoryService | None = None
        self.planner: BuildPlanner | None = None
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
                             self.settings.pricing["min_samples"],
                             self.settings.pricing.get("min_sales", 3))
        catalog = ComponentCatalog.load(self.settings.pricing.get("overrides"))
        self.analyzer = Analyzer(catalog, prices, self.settings.pricing)
        self.service = WatchService(
            WatchStore(database), catalog, prices,
            max_per_user=self.settings.discord.get("max_watches_per_user", 3),
            max_models=self.settings.discord.get("max_watch_models", 8),
        )
        inventory = Inventory(database)
        self.inventory = InventoryService(inventory, catalog, prices)
        self.planner = BuildPlanner(catalog, prices, inventory)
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
                        content: str | None, uid: str | None = None) -> bool:
        if not self._ready.is_set() or self._loop is None:
            return False
        channel = resolve_channel(self.text_channels(), ref)
        if channel is None:
            log.warning("Salon « %s » introuvable sur le serveur : webhook de secours utilisé",
                        ref)
            return False
        future = asyncio.run_coroutine_threadsafe(
            self._send_with_buttons(channel, content=content,
                                    embed=discord.Embed.from_dict(embed) if embed else None,
                                    uid=uid),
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
            self._send_alert(int(owner), to_discord_embed(evaluation),
                             None if evaluation.listing.id == "test" else evaluation.listing.uid),
            self._loop,
        )
        try:
            return future.result(30)
        except Exception:  # noqa: BLE001
            log.exception("Échec de l'envoi de l'alerte à %s", owner)
            return False

    async def _send_with_buttons(self, target: Any, *, uid: str | None, **kwargs: Any) -> Any:
        if uid:
            kwargs["view"] = alert_view(uid)
        return await target.send(**kwargs)

    async def _send_alert(self, user_id: int, embed: discord.Embed,
                          uid: str | None = None) -> bool:
        try:
            user = self.client.get_user(user_id) or await self.client.fetch_user(user_id)
            await self._send_with_buttons(user, embed=embed, uid=uid)
            return True
        except discord.HTTPException as exc:
            log.info("Message privé impossible pour %s (HTTP %s, code %s : %s), essai dans le "
                     "salon", user_id, exc.status, exc.code, exc.text)
        if not self.fallback_channel_id:
            return False
        channel = (self.client.get_channel(self.fallback_channel_id)
                   or await self.client.fetch_channel(self.fallback_channel_id))
        await self._send_with_buttons(
            channel, uid=uid,
            content=f"<@{user_id}> une annonce correspond à ta liste de souhaits :",
            embed=embed, allowed_mentions=discord.AllowedMentions(users=True),
        )
        return True

    # -- Événements et commandes ----------------------------------------------------------

    def _register_events(self) -> None:
        @self.tree.error
        async def on_app_command_error(interaction: discord.Interaction,
                                       error: app_commands.AppCommandError) -> None:
            name = interaction.command.qualified_name if interaction.command else "?"
            if is_expired_interaction(error):
                # Discord laisse 3 s pour répondre ; au-delà (bot ralenti, réseau qui
                # revient après une veille), la commande est perdue : rien à faire de plus.
                log.warning("Commande /%s arrivée trop tard (délai Discord de 3 s dépassé) : "
                            "il suffit de la relancer.", name)
                return
            log.error("Erreur dans la commande /%s", name, exc_info=error)

        @self.client.event
        async def setup_hook() -> None:
            # Boutons des alertes : toujours actifs, même après un redémarrage du bot.
            self.client.add_dynamic_items(BuyButton, SkipButton)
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
        self._register_stock_commands()
        self._register_build_commands()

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

        @self.tree.command(name="redemarrer",
                           description="Redémarrer le bot (à la fin de la tournée en cours)")
        @app_commands.default_permissions(manage_guild=True)
        async def redemarrer(interaction: discord.Interaction) -> None:
            await interaction.response.send_message(self.request_restart(str(interaction.user)),
                                                    ephemeral=True)

        @self.tree.command(name="statut", description="État du bot de recherche")
        async def statut(interaction: discord.Interaction) -> None:
            # Souhaits lus avec la connexion SQLite de ce thread (pas celle de la recherche).
            await reply(interaction, lambda: self.status(self._service.store.all()))

    def request_restart(self, user: str) -> str:
        if self.on_restart is None:
            return "❌ Redémarrage indisponible : le bot ne tourne pas en surveillance continue."
        log.info("Redémarrage demandé sur Discord par %s", user)
        self.on_restart(f"Redémarrage demandé par {user}")
        return ("🔄 Redémarrage demandé : il aura lieu dès la fin de la tournée en cours "
                "(message dans #bot-status).")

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

    def _register_stock_commands(self) -> None:
        stock = app_commands.Group(name="stock", description="Tes achats, reventes et marges")

        async def answer(interaction: discord.Interaction, action: Callable[[], str]) -> None:
            try:
                message = action()
            except InventoryError as exc:
                message = f"❌ {exc}"
            await interaction.response.send_message(message, ephemeral=True)

        def owner(interaction: discord.Interaction) -> str:
            return str(interaction.user.id)

        @stock.command(name="liste", description="Voir ton stock et sa valeur actuelle")
        async def liste(interaction: discord.Interaction) -> None:
            await answer(interaction, lambda: self._stock.describe_stock(owner(interaction)))

        @stock.command(name="ajouter", description="Ajouter un achat fait hors du bot")
        @app_commands.describe(article="ex. RTX 3070 Founders", prix="prix payé, frais compris")
        async def ajouter(interaction: discord.Interaction, article: str,
                          prix: app_commands.Range[float, 0.01, 100000.0]) -> None:
            await answer(interaction, lambda: self._stock.add_manual(owner(interaction),
                                                                     article, prix))

        @stock.command(name="vendu", description="Enregistrer la revente d'un article")
        @app_commands.describe(article="article de ton stock", prix="prix de revente encaissé")
        async def vendu(interaction: discord.Interaction, article: int,
                        prix: app_commands.Range[float, 0.0, 100000.0]) -> None:
            await answer(interaction, lambda: self._stock.sell(owner(interaction), article,
                                                               prix))

        @stock.command(name="retirer", description="Supprimer un article (erreur de saisie)")
        @app_commands.describe(article="article à supprimer")
        async def retirer(interaction: discord.Interaction, article: int) -> None:
            await answer(interaction, lambda: self._stock.remove(owner(interaction), article))

        @stock.command(name="bilan", description="Achats, ventes et marge réalisée")
        @app_commands.describe(jours="période en jours (30 par défaut)")
        async def bilan(interaction: discord.Interaction,
                        jours: app_commands.Range[int, 1, 3650] = 30) -> None:
            await answer(interaction, lambda: self._stock.report(owner(interaction), jours))

        async def items_choices(interaction: discord.Interaction,
                                current: str) -> list[app_commands.Choice[int]]:
            items = self._stock.inventory.in_stock(owner(interaction))
            return [app_commands.Choice(name=f"{i.id} · {i.title[:80]}", value=i.id)
                    for i in items if current.lower() in f"{i.id} {i.title}".lower()][:25]

        vendu.autocomplete("article")(items_choices)
        retirer.autocomplete("article")(items_choices)
        self.tree.add_command(stock)

    def _register_build_commands(self) -> None:
        pc = app_commands.Group(name="pc", description="Rentabilité des PC à monter")

        @pc.command(name="configs", description="Coût et marge des configurations prévues")
        async def configs(interaction: discord.Interaction) -> None:
            assert self.planner is not None
            text = self.planner.overview(load_builds(self.settings.builds),
                                         str(interaction.user.id))
            await interaction.response.send_message(text, ephemeral=True)

        @pc.command(name="rentabilite", description="Chiffrer une configuration à la volée")
        @app_commands.describe(pieces="pièces séparées par des virgules, ex. ryzen 5 5600, "
                                      "b550, ddr4 16go, rtx 3070, ssd nvme 1to, alim 650w gold",
                               prix_vente="prix de revente visé",
                               frais="boîtier, ventirad, etc. (total en euros)")
        async def rentabilite(interaction: discord.Interaction, pieces: str,
                              prix_vente: app_commands.Range[float, 0.0, 100000.0] | None = None,
                              frais: app_commands.Range[float, 0.0, 10000.0] = 0.0) -> None:
            assert self.planner is not None
            try:
                build = Build("Config à la volée", parse_parts(pieces), prix_vente,
                              {"frais divers": frais} if frais else {})
                text = self.planner.describe(self.planner.plan(build, str(interaction.user.id)))
            except BuildError as exc:
                text = f"❌ {exc}"
            await interaction.response.send_message(text[:1900], ephemeral=True)

        self.tree.add_command(pc)

    @property
    def _stock(self) -> InventoryService:
        assert self.inventory is not None
        return self.inventory

    @property
    def _service(self) -> WatchService:
        assert self.service is not None
        return self.service


# -- Boutons sous les alertes ----------------------------------------------------------------
# Boutons « persistants » : leur identifiant contient l'annonce, ils restent utilisables
# après un redémarrage. Le bot Discord en cours est retrouvé via ``client.pc_bot``.

UID_PATTERN = r"(?P<uid>[a-z]+:[\w-]+)"


def _bot_of(interaction: discord.Interaction) -> DiscordBot:
    return interaction.client.pc_bot  # type: ignore[attr-defined]


def price_value(text: str) -> float:
    """« 245 », « 245,50 € » -> 245.5 ; ValueError si illisible."""
    cleaned = re.sub(r"[^\d,.]", "", text).replace(",", ".")
    return float(cleaned)


EXPIRED_INTERACTION = 10062  # « Unknown interaction » : délai de réponse de 3 s dépassé


def is_expired_interaction(error: BaseException) -> bool:
    original = getattr(error, "original", error)
    return isinstance(original, discord.NotFound) and original.code == EXPIRED_INTERACTION


MODAL_LABEL_MAX = 45  # limite Discord du libellé d'un champ de formulaire


def modal_label(prefix: str, title: str) -> str:
    """Libellé de formulaire coupé (avec « … ») pour tenir dans la limite Discord."""
    title = " ".join(title.split()) or "l'annonce"
    room = MODAL_LABEL_MAX - len(prefix)
    if len(title) > room:
        title = title[:room - 1].rstrip() + "…"
    return prefix + title


class PurchaseModal(discord.ui.Modal, title="Ajouter à mon stock"):
    def __init__(self, uid: str, title: str, price: float):
        super().__init__()
        self.uid = uid
        self.price = discord.ui.TextInput(label=modal_label("Prix payé pour : ", title),
                                          default=f"{price:.0f}", max_length=10)
        self.add_item(self.price)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            message = _bot_of(interaction)._stock.add_from_listing(
                str(interaction.user.id), self.uid, price_value(self.price.value))
        except ValueError:
            message = "❌ Prix illisible : indique un nombre, ex. 245."
        except InventoryError as exc:
            message = f"❌ {exc}"
        await interaction.response.send_message(message, ephemeral=True)


class BuyButton(discord.ui.DynamicItem[discord.ui.Button],
                template=r"pcbot:buy:" + UID_PATTERN):
    def __init__(self, uid: str):
        super().__init__(discord.ui.Button(label="Acheté", emoji="✅",
                                           style=discord.ButtonStyle.success,
                                           custom_id=f"pcbot:buy:{uid}"))
        self.uid = uid

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button,
                             match: re.Match[str]) -> BuyButton:
        return cls(match["uid"])

    async def callback(self, interaction: discord.Interaction) -> None:
        known = _bot_of(interaction)._stock.listing_title_and_price(self.uid)
        if known is None:
            await interaction.response.send_message(
                "❌ Annonce inconnue du bot : ajoute-la avec /stock ajouter.", ephemeral=True)
            return
        await interaction.response.send_modal(PurchaseModal(self.uid, *known))


class SkipButton(discord.ui.DynamicItem[discord.ui.Button],
                 template=r"pcbot:skip:" + UID_PATTERN):
    def __init__(self, uid: str):
        super().__init__(discord.ui.Button(label="Pas intéressé", emoji="❌",
                                           style=discord.ButtonStyle.secondary,
                                           custom_id=f"pcbot:skip:{uid}"))
        self.uid = uid

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button,
                             match: re.Match[str]) -> SkipButton:
        return cls(match["uid"])

    async def callback(self, interaction: discord.Interaction) -> None:
        _bot_of(interaction)._stock.inventory.record_feedback(
            self.uid, str(interaction.user.id), "skip")
        await interaction.response.send_message("Noté, merci pour le retour.", ephemeral=True)


def alert_view(uid: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(BuyButton(uid))
    view.add_item(SkipButton(uid))
    return view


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
