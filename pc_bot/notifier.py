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
    Category.KIT: "📦",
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


class DiscordNotifier:
    def __init__(self, webhooks: dict[str, str], *, post: Callable[..., Any] | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.webhooks = webhooks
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
        url = (evaluation.watch and self.webhooks.get("watch")) or self.webhook_for(
            evaluation.classification.category)
        if not url:
            log.warning("Aucun webhook Discord configuré pour %s",
                        evaluation.classification.category)
            return False
        return self._send(url, {"username": "PC Bot", "embeds": [build_embed(evaluation)]})

    def status(self, message: str) -> bool:
        url = self.webhooks.get("default")
        return bool(url) and self._send(url, {"username": "PC Bot", "content": message})
