import pytest

from pc_bot.http import BlockedError, HTTPStatusError, PoliteClient


class FakeResponse:
    def __init__(self, status=200, text="{}", headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {"Content-Type": "application/json"}


class FakeSession:
    def __init__(self, responses):
        self.responses = responses
        self.calls = 0

    def request(self, method, url, **kwargs):
        self.calls += 1
        return self.responses.pop(0)

    def close(self):
        pass


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def make_client(responses, clock):
    sessions = []

    def factory():
        session = FakeSession(responses)
        sessions.append(session)
        return session

    client = PoliteClient("test", min_delay=2, max_delay=3, sleep=clock.sleep, clock=clock,
                          session_factory=factory, block_cooldown_minutes=10)
    return client, sessions


def test_requests_are_spaced_out():
    clock = Clock()
    client, _ = make_client([FakeResponse(), FakeResponse()], clock)
    client.get("https://a")
    client.get("https://a")
    assert 2 <= clock.slept[-1] <= 3


def test_retry_after_is_respected():
    clock = Clock()
    client, _ = make_client([FakeResponse(503, headers={"Retry-After": "7"}), FakeResponse()],
                            clock)
    assert client.get("https://a").status_code == 200
    assert 7 in clock.slept


def test_block_triggers_cooldown_and_new_session():
    clock = Clock()
    client, sessions = make_client([FakeResponse(403)], clock)
    with pytest.raises(BlockedError):
        client.get("https://a")
    assert len(sessions) == 2
    assert client.cooldown_remaining >= 9 * 60
    with pytest.raises(BlockedError, match="en pause"):
        client.get("https://a")


def test_captcha_page_counts_as_block():
    clock = Clock()
    page = FakeResponse(200, '<script src="https://geo.captcha-delivery.com/x.js">',
                        {"Content-Type": "text/html"})
    client, _ = make_client([page], clock)
    with pytest.raises(BlockedError):
        client.get("https://a")


def test_cooldown_grows_on_repeated_blocks():
    clock = Clock()
    client, _ = make_client([FakeResponse(403), FakeResponse(403)], clock)
    with pytest.raises(BlockedError):
        client.get("https://a")
    first = client.cooldown_remaining
    clock.now += first
    with pytest.raises(BlockedError):
        client.get("https://a")
    assert client.cooldown_remaining > first


def test_client_errors_raise_status_error_without_cooldown():
    clock = Clock()
    client, _ = make_client([FakeResponse(401)], clock)
    with pytest.raises(HTTPStatusError) as info:
        client.get("https://a")
    assert info.value.status == 401
    assert client.cooldown_remaining == 0


def test_cloudflare_challenge_counts_as_block():
    clock = Clock()
    page = FakeResponse(200, "<html><head><title>Just a moment...</title>",
                        {"Content-Type": "text/html"})
    client, _ = make_client([page], clock)
    with pytest.raises(BlockedError):
        client.get("https://a")
    clock2 = Clock()
    flagged = FakeResponse(403, "", {"Content-Type": "text/html", "cf-mitigated": "challenge"})
    client2, _ = make_client([flagged], clock2)
    with pytest.raises(BlockedError):
        client2.get("https://a")
