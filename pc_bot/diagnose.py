"""Diagnostic de l'accès à Vinted et Leboncoin depuis la machine de l'utilisateur.

Teste plusieurs empreintes de navigateur et plusieurs façons d'interroger chaque site, puis
affiche un résumé court à copier-coller pour corriger les connecteurs.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path

from curl_cffi import requests

from .http import BROWSER_HEADERS
from .sources.leboncoin import API_KEY, API_URL, extract_ads_from_html, parse_ad
from .sources.vinted import extract_catalog_items, parse_item

IMPERSONATIONS = ["chrome", "chrome131", "safari", "firefox", "edge"]
VINTED = "https://www.vinted.fr"
LEBONCOIN = "https://www.leboncoin.fr"
PAUSE = 2.0


def _describe(response) -> str:
    content_type = response.headers.get("Content-Type", "").split(";")[0]
    text = response.text or ""
    details = [f"HTTP {response.status_code}", content_type or "?", f"{len(text)} car."]
    lowered = text[:5000].lower()
    if "captcha-delivery.com" in lowered or "datadome" in lowered:
        details.append("CAPTCHA DataDome")
    if "cf-chl" in lowered or "just a moment" in lowered:
        details.append("défi Cloudflare")
    if "json" in content_type:
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                details.append("clés JSON: " + ",".join(list(data)[:6]))
                for key in ("items", "ads"):
                    if isinstance(data.get(key), list):
                        details.append(f"{len(data[key])} {key}")
        except ValueError:
            details.append("JSON invalide")
    elif text:
        if "__NEXT_DATA__" in text:
            details.append("__NEXT_DATA__ présent")
        if "self.__next_f" in text:
            details.append("flux Next.js (app router)")
    if response.status_code >= 400 and "json" in content_type:
        details.append("corps: " + " ".join(text[:160].split()))
    return " | ".join(details)


API_PATHS = re.compile(r'(/(?:web/)?api/[A-Za-z0-9_/.\-]{3,60})')


def _try(label: str, call: Callable[[], object], out: list[str]):
    response = None
    try:
        response = call()
        out.append(f"  {label:28} {_describe(response)}")
    except Exception as exc:  # noqa: BLE001 - le diagnostic doit tout rapporter
        out.append(f"  {label:28} ERREUR {type(exc).__name__}: {str(exc)[:160]}")
    time.sleep(PAUSE)
    return response


def _extraction(label: str, raw: list, parse: Callable, out: list[str]) -> None:
    listings = [listing for item in raw if (listing := parse(item))]
    line = f"  {label:28} {len(raw)} trouvées, {len(listings)} lisibles"
    if listings:
        first = listings[0]
        line += f" | ex. « {first.title[:40]} » {first.price:.0f} € {first.url[:60]}"
    elif raw:
        line += f" | clés: {','.join(list(raw[0])[:12])}"
    out.append(line)


def _session(impersonate: str, proxy: str | None):
    proxies = {"http": proxy, "https": proxy} if proxy else None
    return requests.Session(impersonate=impersonate, headers=BROWSER_HEADERS, timeout=25,
                            proxies=proxies)


def check_vinted(session, out: list[str]) -> None:
    json_headers = {"Accept": "application/json, text/plain, */*",
                    "Referer": f"{VINTED}/catalog?search_text=rtx"}
    _try("vinted accueil", lambda: session.get(f"{VINTED}/"), out)
    cookies = sorted(session.cookies.keys())
    out.append(f"  {'vinted cookies':28} {', '.join(cookies) or 'aucun'}")
    params = {"page": 1, "per_page": 5, "search_text": "rtx", "order": "newest_first",
              "currency": "EUR"}
    _try("vinted api complète", lambda: session.get(
        f"{VINTED}/api/v2/catalog/items", params=params, headers=json_headers), out)
    _try("vinted api minimale", lambda: session.get(
        f"{VINTED}/api/v2/catalog/items", params={"search_text": "rtx"}, headers=json_headers),
        out)
    page = _try("vinted page catalogue", lambda: session.get(
        f"{VINTED}/catalog", params={"search_text": "rtx", "order": "newest_first"}), out)
    if page is not None and page.status_code == 200:
        try:
            _extraction("vinted extraction", extract_catalog_items(page.text), parse_item, out)
        except Exception as exc:  # noqa: BLE001
            out.append(f"  {'vinted extraction':28} ERREUR {type(exc).__name__}: {exc}")
        paths = sorted(set(API_PATHS.findall(page.text)))[:15]
        out.append(f"  {'vinted chemins api':28} {', '.join(paths) or 'aucun'}")


def check_leboncoin(session, out: list[str]) -> None:
    _try("leboncoin accueil", lambda: session.get(f"{LEBONCOIN}/"), out)
    payload = {"filters": {"enums": {"ad_type": ["offer"]}, "keywords": {"text": "rtx"},
                           "location": {"shippable": True}},
               "limit": 5, "offset": 0, "sort_by": "time", "sort_order": "desc"}
    headers = {"Accept": "*/*", "Content-Type": "application/json", "Origin": LEBONCOIN,
               "Referer": f"{LEBONCOIN}/", "api_key": API_KEY}
    _try("leboncoin api", lambda: session.post(API_URL, data=json.dumps(payload),
                                               headers=headers), out)
    page = _try("leboncoin page recherche", lambda: session.get(
        f"{LEBONCOIN}/recherche", params={"text": "rtx", "shippable": 1}), out)
    if page is not None and page.status_code == 200:
        try:
            _extraction("leboncoin extraction", extract_ads_from_html(page.text), parse_ad, out)
        except Exception as exc:  # noqa: BLE001
            out.append(f"  {'leboncoin extraction':28} ERREUR {type(exc).__name__}: {exc}")


def run_diagnostic(proxy: str | None = None, report_path: str | Path = "logs/diagnostic.txt",
                   impersonations: list[str] | None = None,
                   echo: Callable[[str], None] = print) -> list[str]:
    out = [f"curl_cffi {_curl_version()}",
           f"proxy : {'oui' if proxy else 'non'}"]
    echo("\n".join(out))
    for impersonate in impersonations or IMPERSONATIONS:
        block = [f"[{impersonate}]"]
        try:
            session = _session(impersonate, proxy)
        except Exception as exc:  # noqa: BLE001
            block.append(f"  indisponible : {exc}")
        else:
            check_vinted(session, block)
            check_leboncoin(session, block)
            session.close()
        echo("\n".join(block))
        out.extend(block)
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    echo(f"\nRésumé enregistré dans {path}")
    return out


def _curl_version() -> str:
    try:
        from importlib.metadata import version

        return version("curl_cffi")
    except Exception:  # noqa: BLE001
        return "?"
