"""Doubles de test partagés pour les connecteurs."""

import json
from pathlib import Path

from pc_bot.http import HTTPStatusError

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeResponse:
    def __init__(self, payload=None, text=""):
        self.payload = payload
        self.text = text if payload is None else json.dumps(payload)
        self.status_code = 200

    def json(self):
        return self.payload if self.payload is not None else json.loads(self.text)


class FakeClient:
    """Rejoue des réponses selon un fragment d'URL et enregistre les appels."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.resets = 0

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        for fragment, responses in self.routes.items():
            if fragment in url:
                response = responses.pop(0) if isinstance(responses, list) else responses
                if isinstance(response, int):
                    raise HTTPStatusError(response, url)
                return response
        return FakeResponse(text="<html></html>")

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def reset_session(self):
        self.resets += 1
