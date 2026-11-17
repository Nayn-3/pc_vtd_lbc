"""Chargement de la configuration (YAML) et des secrets (.env)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from .models import Category

DEFAULT_CONFIG_PATH = Path("config/config.yaml")


@dataclass(frozen=True)
class Search:
    query: str
    max_price: float | None = None
    # Recherche lancée à chaque tournée, même quand la source fait tourner les autres.
    priority: bool = False
    # Fréquence relative dans la rotation (searches_per_cycle) : 3 passe trois fois plus
    # souvent que 1. Sans effet sur les recherches prioritaires.
    weight: float = 1.0


@dataclass(frozen=True)
class WatchItem:
    """Modèle recherché pour soi : toute annonce sous ``max_price`` est signalée."""

    query: str
    max_price: float


@dataclass
class Settings:
    general: dict[str, Any]
    pricing: dict[str, Any]
    http: dict[str, Any]
    sources: dict[str, dict[str, Any]]
    searches: list[Search]
    webhooks: dict[str, str] = field(default_factory=dict)
    watchlist: list[WatchItem] = field(default_factory=list)
    # Bot Discord (commandes) : jeton, serveur, salon de secours et limites.
    discord: dict[str, Any] = field(default_factory=dict)
    # Configurations de PC à monter (section « builds » brute, voir pc_bot.builds).
    builds: list[dict[str, Any]] = field(default_factory=list)

    def max_price(self, category: Category) -> float | None:
        return self.pricing.get("max_price", {}).get(category.value)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Fusionne récursivement ``override`` dans une copie de ``base``."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_default_config() -> dict[str, Any]:
    text = resources.files("pc_bot.data").joinpath("default_config.yaml").read_text("utf-8")
    return yaml.safe_load(text)


# Noms de variables acceptés en plus de DISCORD_WEBHOOK_<CATÉGORIE> (le premier rempli gagne).
WEBHOOK_ALIASES = {"cooling": ("AIO", "WATERCOOLING")}


def read_webhooks(environ: dict[str, str] | os._Environ[str] | None = None) -> dict[str, str]:
    environ = os.environ if environ is None else environ
    names = [c.value for c in Category] + ["watch", "default"]
    webhooks = {}
    for name in names:
        for suffix in (name.upper(), *WEBHOOK_ALIASES.get(name, ())):
            url = (environ.get(f"DISCORD_WEBHOOK_{suffix}") or "").strip()
            if url:
                webhooks[name] = url
                break
    return webhooks


def parse_searches(raw: list[Any]) -> list[Search]:
    return [
        Search(query=s["query"], max_price=s.get("max_price"),
               priority=bool(s.get("priority", False)),
               weight=max(float(s.get("weight", 1.0)), 0.1))
        if isinstance(s, dict)
        else Search(query=str(s))
        for s in raw
    ]


def load_settings(path: Path | str | None = None, env_file: Path | str | None = ".env") -> Settings:
    if env_file:
        load_dotenv(env_file)

    raw = load_default_config()
    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if config_path.exists():
        user = yaml.safe_load(config_path.read_text("utf-8")) or {}
        raw = deep_merge(raw, user)
    elif path:
        raise FileNotFoundError(f"Fichier de configuration introuvable : {config_path}")

    http = dict(raw["http"])
    http["proxy"] = os.environ.get("PC_BOT_PROXY") or http.get("proxy")

    searches = parse_searches(raw.get("searches", []))
    return Settings(
        general=raw["general"],
        pricing=raw["pricing"],
        http=http,
        sources=raw["sources"],
        searches=searches,
        webhooks=read_webhooks(),
        watchlist=[WatchItem(str(w["query"]), float(w["max_price"]))
                   for w in raw.get("watchlist") or []],
        discord=read_discord(raw.get("discord") or {}),
        builds=list(raw.get("builds") or []),
    )


def _int_env(name: str) -> int | None:
    value = (os.environ.get(name) or "").strip()
    return int(value) if value.isdigit() else None


def read_discord(config: dict[str, Any]) -> dict[str, Any]:
    return {
        **config,
        "token": (os.environ.get("DISCORD_BOT_TOKEN") or "").strip() or None,
        "guild_id": _int_env("DISCORD_GUILD_ID"),
        "watch_channel_id": _int_env("DISCORD_WATCH_CHANNEL_ID"),
    }
