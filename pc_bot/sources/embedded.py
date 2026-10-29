"""Extraction des données JSON intégrées dans les pages des sites (Next.js)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from typing import Any

# Flux "app router" de Next.js : <script>self.__next_f.push([1,"..."])</script>
FLIGHT_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,\s*"((?:[^"\\]|\\.)*)"\]\)', re.S)
NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)

_decoder = json.JSONDecoder()


def flight_text(page: str) -> str:
    """Concatène et décode les morceaux du flux de données Next.js d'une page."""
    chunks = []
    for match in FLIGHT_CHUNK.finditer(page):
        try:
            chunks.append(json.loads(f'"{match.group(1)}"'))
        except ValueError:
            continue
    return "".join(chunks)


def next_data(page: str) -> dict[str, Any] | None:
    match = NEXT_DATA.search(page)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except ValueError:
        return None


def json_values_at(text: str, pattern: str) -> Iterator[Any]:
    """Décode la valeur JSON qui suit chaque occurrence de ``pattern`` (une regex)."""
    for match in re.finditer(pattern, text):
        try:
            value, _ = _decoder.raw_decode(text, match.end())
        except ValueError:
            continue
        yield value


def json_objects_at(text: str, pattern: str) -> Iterator[Any]:
    """Décode l'objet JSON qui commence à chaque occurrence de ``pattern``."""
    for match in re.finditer(pattern, text):
        try:
            value, _ = _decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        yield value


def walk_dicts(value: Any) -> Iterator[dict[str, Any]]:
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            yield current
            stack.extend(reversed(list(current.values())))
        elif isinstance(current, list):
            stack.extend(reversed(current))


def collect(values: Iterator[Any], predicate: Callable[[dict[str, Any]], bool],
            key: str) -> dict[str, dict[str, Any]]:
    """Dictionnaires uniques (par ``key``) satisfaisant ``predicate``, dans l'ordre d'apparition."""
    found: dict[str, dict[str, Any]] = {}
    for value in values:
        for item in walk_dicts(value):
            if predicate(item):
                found.setdefault(str(item[key]), item)
    return found
