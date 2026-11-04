"""Envoi des bonnes affaires sur Discord via des webhooks (un salon par catégorie)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from curl_cffi import requests

from .analyzer import euros, percent
from .models import Category, ConditionStatus, Evaluation

log = logging.getLogger(__name__)

EMOJIS = {
    Category.GPU: "🎮",
    Category.CPU: "🧠",
    Category.MOTHERBOARD: "🧩",
    Category.RAM: "💾",
    Category.SSD: "💽",
    Category.PSU: "🔌",
    Category.COOLING: "💧",
    Category.CASE: "🗄️",
    Category.KIT: "📦",
    Category.PC: "🖥️",
    Category.SBC: "🍓",
}
SOURCE_LABELS = {"vinted": "Vinted", "leboncoin": "Leboncoin"}


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _bullets(lines: list[str], limit: int = 1024) -> str:
    return _truncate("\n".join(f"• {line}" for line in lines), limit)


def _color(evaluation: Evaluation) -> int:
    if evaluation.condition and evaluation.condition.status is ConditionStatus.REPAIRABLE:
        return 0x9B59B6
    discount = evaluation.discount or 0
    if discount >= 0.40:
        return 0xE74C3C
    if discount >= 0.30:
        return 0xE67E22
    return 0x2ECC71


def build_embed(evaluation: Evaluation) -> dict[str, Any]:
    listing = evaluation.listing
    classification = evaluation.classification
    category = classification.category
    assert category is not None and evaluation.reference is not None
    source = SOURCE_LABELS.get(listing.source, listing.source)

    price = euros(listing.price)
    if evaluation.purchase_cost is not None:
        price += f"\n({euros(evaluation.purchase_cost)} frais et port compris)"
    discount = evaluation.discount or 0
    fields = [
        {"name": "💶 Prix", "value": price, "inline": True},
        {"name": "📊 Référence", "value": euros(evaluation.reference.value), "inline": True},
        {"name": "📉 Remise", "value": f"{'-' if discount >= 0 else '+'}{percent(abs(discount))}",
         "inline": True},
    ]
    if evaluation.net_margin is not None and not evaluation.watch:
        fields.append({"name": "💰 Marge nette", "value": f"~{euros(evaluation.net_margin)}",
                       "inline": True})
    platforms = sorted({c.platform for c in classification.components
                        if c.platform and not c.platform.startswith("DDR")})
    if platforms:
        fields.append({"name": "🖥️ Plateforme", "value": " / ".join(platforms), "inline": True})
    state = evaluation.condition.label if evaluation.condition else "Inconnu"
    if listing.condition:
        state += f"\n({listing.condition})"
    fields.append({"name": "🔧 État", "value": state, "inline": True})
    where = source + (f" · {listing.location}" if listing.location else "")
    if listing.seller_is_pro:
        where += " · pro"
    if listing.seller_reviews == 0:
        where += "\n⚠️ vendeur sans avis"
    elif listing.seller_reviews:
        stars = f"⭐ {listing.seller_rating * 5:.1f}".replace(".", ",") \
            if listing.seller_rating is not None else "⭐"
        where += f"\n{stars} ({listing.seller_reviews} avis)"
    fields.append({"name": "📍 Source", "value": where, "inline": True})
    if evaluation.reasons:
        fields.append({"name": "✅ Pourquoi c'est intéressant",
                       "value": _bullets(evaluation.reasons)})
    if evaluation.warnings:
        fields.append({"name": "⚠️ Points de vigilance", "value": _bullets(evaluation.warnings)})

    embed: dict[str, Any] = {
        "title": _truncate(f"{'⭐ ' if evaluation.watch else ''}{EMOJIS[category]} "
                           f"{classification.label} — {euros(listing.price)}", 256),
        "url": listing.url,
        "description": _truncate(f"**{listing.title}**", 4096),
        "color": _color(evaluation),
        "fields": fields,
        "footer": {"text": f"PC Bot · {source} · {category.label}"},
    }
    if listing.image_url:
        embed["image"] = {"url": listing.image_url}
    if listing.published_at:
        embed["timestamp"] = listing.published_at.isoformat()
    return embed


# Envoie dans un salon via le bot Discord : (salon, fiche ou None, texte ou None,
# identifiant de l'annonce pour les boutons « Acheté » / « Pas intéressé ») -> envoyé ?
ChannelSender = Callable[[str, "dict[str, Any] | None", "str | None", "str | None"], bool]


def _rule_matches(rule: dict[str, Any], evaluation: Evaluation) -> bool:
    """Une règle de routage : toutes ses conditions (model, platform, category) doivent valoir."""
    components = evaluation.classification.components
    category = evaluation.classification.category
    checks = []
    if "model" in rule:
        checks.append(any(c.key.startswith(str(rule["model"]).lower()) for c in components))
    if "platform" in rule:
        checks.append(any((c.platform or "").lower() == str(rule["platform"]).lower()
                          for c in components))
    if "category" in rule:
        checks.append(category is not None and category.value == rule["category"])
    return bool(checks) and all(checks)


def channel_for(evaluation: Evaluation, channels: dict[str, Any],
                routes: list[dict[str, Any]]) -> str | None:
    """Salon cible : règles fines d'abord, puis souhaits, catégorie, et salon par défaut."""
    for rule in routes:
        if rule.get("channel") and _rule_matches(rule, evaluation):
            return str(rule["channel"])
    if evaluation.watch and channels.get("watch"):
        return str(channels["watch"])
    category = evaluation.classification.category
    target = channels.get(category.value) if category is not None else None
    target = target or channels.get("default")
    return str(target) if target else None


class DiscordNotifier:
    def __init__(self, webhooks: dict[str, str], *, channels: dict[str, Any] | None = None,
                 routes: list[dict[str, Any]] | None = None,
                 post: Callable[..., Any] | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.webhooks = webhooks
        self.channels = channels or {}
        self.routes = routes or []
        # Branché au démarrage du bot Discord ; les webhooks servent alors de secours.
        self.channel_sender: ChannelSender | None = None
        self.post = post or requests.post
        self.sleep = sleep

    def webhook_for(self, category: Category | None) -> str | None:
        if category is not None and category.value in self.webhooks:
            return self.webhooks[category.value]
        return self.webhooks.get("default")

    def _send(self, url: str, payload: dict[str, Any]) -> bool:
        for _ in range(3):
            try:
                response = self.post(url, json=payload, timeout=15)
            except requests.RequestsError as exc:
                log.warning("Discord injoignable : %s", exc)
                self.sleep(5)
                continue
            if response.status_code == 429:
                retry = float((response.json() or {}).get("retry_after", 2))
                self.sleep(retry + 0.5)
                continue
            if response.status_code >= 400:
                log.error("Discord a refusé le message (HTTP %s) : %s", response.status_code,
                          response.text[:300])
                return False
            return True
        return False

    def notify(self, evaluation: Evaluation) -> bool:
        embed = build_embed(evaluation)
        if self.channel_sender is not None:
            channel = channel_for(evaluation, self.channels, self.routes)
            uid = None if evaluation.listing.id == "test" else evaluation.listing.uid
            if channel and self.channel_sender(channel, embed, None, uid):
                return True
        url = (evaluation.watch and self.webhooks.get("watch")) or self.webhook_for(
            evaluation.classification.category)
        if not url:
            log.warning("Alerte %s non envoyée : ni salon joignable par le bot, ni webhook",
                        evaluation.classification.category)
            return False
        return self._send(url, {"username": "PC Bot", "embeds": [embed]})

    def status(self, message: str) -> bool:
        default = self.channels.get("default")
        if self.channel_sender is not None and default:
            if self.channel_sender(str(default), None, message, None):
                return True
        url = self.webhooks.get("default")
        return bool(url) and self._send(url, {"username": "PC Bot", "content": message})
