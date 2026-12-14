"""Shared test helpers: a fake HTTP session so no test ever touches the network."""

import json
import sys
from pathlib import Path

import pytest
import requests

# Make the repo root importable when pytest is started as plain "pytest" from any folder.
sys.path.insert(0, str(Path(__file__).parent.parent))

from digest import youtube  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "youtube"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_json(name: str) -> dict:
    return json.loads(fixture_bytes(name))


class FakeResponse:
    def __init__(self, status_code: int = 200, body: bytes | dict | str = b""):
        self.status_code = status_code
        if isinstance(body, dict):
            body = json.dumps(body)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.content = body
        self.text = body.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.content)


class FakeSession:
    """Answers GET requests from a list of rules and records every call.

    A rule is (url_part, param_name, param_value, answer). The answer is a FakeResponse, an
    exception instance to raise, or a list of those used one per call (the last one repeats).
    Requests that match no rule raise, so a test notices an unexpected call.
    """

    def __init__(self, rules=None):
        self.rules = list(rules or [])
        self.calls: list[tuple[str, dict]] = []

    def add(self, url_part: str, param_name: str | None, param_value: str | None, answer) -> "FakeSession":
        self.rules.append((url_part, param_name, param_value, answer))
        return self

    def get(self, url, params=None, timeout=None):
        assert timeout, "every request must have a timeout"
        params = params or {}
        self.calls.append((url, dict(params)))
        for url_part, name, value, answer in self.rules:
            if url_part in url and (name is None or str(params.get(name)) == value):
                if isinstance(answer, list):
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"unexpected request: {url} {params}")


@pytest.fixture(autouse=True)
def no_retry_pause(monkeypatch):
    monkeypatch.setattr(youtube, "RETRY_PAUSE_SECONDS", 0)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Belt and braces: a real requests call in a test fails loudly."""

    def blocked(*args, **kwargs):
        raise RuntimeError("tests must not use the network")

    monkeypatch.setattr(requests.Session, "request", blocked)


@pytest.fixture
def clean_env(monkeypatch):
    for name in (
        "GEMINI_API_KEY", "YOUTUBE_API_KEY", "LOOKBACK_DAYS", "BACKFILL_PER_CHANNEL",
        "MAX_VIDEOS_KEPT", "HTTP_TIMEOUT_SECONDS", "GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID",
        # The optional settings, so a developer's shell cannot change test results.
        "GEMINI_MODELS", "MAX_SUMMARIES_PER_RUN", "MAX_LLM_REQUESTS_PER_DAY", "MAX_VIDEO_HOURS_PER_DAY",
        "MAX_VIDEO_MINUTES", "MAX_ATTEMPTS", "MAX_SUMMARIZE_MINUTES",
    ):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch
