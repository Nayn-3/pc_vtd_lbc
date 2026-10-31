"""Client HTTP « poli » : empreinte de navigateur, rythme humain, retrait si blocage."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import Any

from curl_cffi import requests

log = logging.getLogger(__name__)

BROWSER_HEADERS = {
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.7,en;q=0.6",
}
RETRY_STATUSES = {429, 500, 502, 503, 504}
BLOCK_STATUSES = {403}


class BlockedError(Exception):
    """Le site refuse nos requêtes (captcha, anti-bot) : il faut faire une pause."""


class HTTPStatusError(Exception):
    def __init__(self, status: int, url: str):
        super().__init__(f"HTTP {status} sur {url}")
        self.status = status


class PoliteClient:
    """Session curl_cffi qui imite Chrome et espace ses requêtes de façon aléatoire.

    - empreinte TLS/HTTP2 d'un vrai navigateur (``impersonate``) et cookies conservés ;
    - délai aléatoire entre deux requêtes vers le même site ;
    - nouvelles tentatives espacées sur 429/5xx, en respectant ``Retry-After`` ;
    - pause prolongée (cooldown exponentiel) quand le site bloque.
    """

    def __init__(self, name: str, *, impersonate: str = "chrome", min_delay: float = 4,
                 max_delay: float = 10, timeout: float = 25, proxy: str | None = None,
                 block_cooldown_minutes: float = 15, max_cooldown_minutes: float = 180,
                 retries: int = 2, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, session_factory=None, **_: Any):
        self.name = name
        self.impersonate = impersonate
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.timeout = timeout
        self.proxy = proxy
        self.base_cooldown = block_cooldown_minutes * 60
        self.max_cooldown = max_cooldown_minutes * 60
        self.retries = retries
        self.sleep = sleep
        self.clock = clock
        self.session_factory = session_factory or self._new_session
        self.session = self.session_factory()
        self._last_request = 0.0
        self._blocked_until = 0.0
        self._strikes = 0

    def _new_session(self):
        proxies = {"http": self.proxy, "https": self.proxy} if self.proxy else None
        return requests.Session(impersonate=self.impersonate, proxies=proxies,
                                headers=BROWSER_HEADERS, timeout=self.timeout)

    def reset_session(self) -> None:
        try:
            self.session.close()
        except Exception:  # noqa: BLE001 - la fermeture ne doit jamais faire échouer le bot
            pass
        self.session = self.session_factory()

    @property
    def cooldown_remaining(self) -> float:
        return max(0.0, self._blocked_until - self.clock())

    def _pace(self) -> None:
        wait = random.uniform(self.min_delay, self.max_delay)
        elapsed = self.clock() - self._last_request
        if elapsed < wait:
            self.sleep(wait - elapsed)

    def _block(self, reason: str) -> BlockedError:
        cooldown = min(self.base_cooldown * 2 ** self._strikes, self.max_cooldown)
        cooldown *= random.uniform(0.9, 1.3)
        self._strikes += 1
        self._blocked_until = self.clock() + cooldown
        self.reset_session()
        log.warning("%s : bloqué (%s), pause de %.0f min", self.name, reason, cooldown / 60)
        return BlockedError(f"{self.name} bloqué : {reason}")

    def request(self, method: str, url: str, **kwargs: Any):
        if self.cooldown_remaining > 0:
            minutes = self.cooldown_remaining / 60
            raise BlockedError(f"{self.name} en pause encore {minutes:.0f} min")

        for attempt in range(self.retries + 1):
            self._pace()
            self._last_request = self.clock()
            try:
                response = self.session.request(method, url, **kwargs)
            except requests.RequestsError as exc:
                if attempt == self.retries:
                    raise
                log.info("%s : erreur réseau (%s), nouvelle tentative", self.name, exc)
                self.sleep(5 * (attempt + 1))
                continue

            if response.status_code in BLOCK_STATUSES or _looks_like_captcha(response):
                raise self._block(f"HTTP {response.status_code}")
            if response.status_code in RETRY_STATUSES and attempt < self.retries:
                delay = _retry_after(response) or 15 * (attempt + 1) * random.uniform(1, 1.5)
                log.info("%s : HTTP %s, nouvelle tentative dans %.0f s", self.name,
                         response.status_code, delay)
                self.sleep(delay)
                continue
            if response.status_code == 429:
                raise self._block("trop de requêtes (429)")
            if response.status_code >= 400:
                raise HTTPStatusError(response.status_code, url)
            self._strikes = 0
            return response
        raise RuntimeError("unreachable")

    def get(self, url: str, **kwargs: Any):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any):
        return self.request("POST", url, **kwargs)


def _retry_after(response) -> float | None:
    value = response.headers.get("Retry-After")
    try:
        return float(value) if value else None
    except ValueError:
        return None


def _looks_like_captcha(response) -> bool:
    """Page de vérification anti-bot (DataDome, défi Cloudflare) au lieu du contenu."""
    if response.headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    content_type = response.headers.get("Content-Type", "")
    if "html" not in content_type:
        return False
    head = response.text[:3000].lower()
    if "captcha-delivery.com" in head or ("datadome" in head and "captcha" in head):
        return True
    return "<title>just a moment" in head or "challenges.cloudflare.com" in head
