import json

import pytest
import requests

from digest.summarize import gemini, prompt, step
from digest.summarize.gemini import GeminiClient, GeminiError, classify

KEY = "secret-test-key"


class Response:
    def __init__(self, status_code=200, body=None, headers=None):
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body) if body is not None else ""
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class PostSession:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def post(self, url, headers=None, json=None, timeout=None):
        assert timeout
        self.calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def completed(text):
    return {
        "status": "completed",
        "steps": [{"type": "thought"}, {"type": "model_output", "content": [{"type": "text", "text": text}]}],
        "usage": {"total_input_tokens": 17700, "total_output_tokens": 300, "total_tokens": 18000},
    }


def test_video_request_body_and_key_only_in_header():
    session = PostSession(Response(200, completed('{"tldr": "x"}')))
    client = GeminiClient(KEY, "gemini-3.8-flash", session=session)
    data, usage = client.summarize_video(
        "https://www.youtube.com/watch?v=abc", "prompt text", "system", prompt.SUMMARY_SCHEMA, fps=0.5, end_offset_seconds=3600
    )
    assert data == {"tldr": "x"} and usage.input_tokens == 17700 and usage.total_tokens == 18000
    call = session.calls[0]
    body = call["json"]
    assert call["url"] == gemini.API_URL and KEY not in call["url"]
    assert call["headers"]["x-goog-api-key"] == KEY
    assert KEY not in json.dumps(body)
    assert body["store"] is False and body["model"] == "gemini-3.8-flash"
    assert body["input"][0] == {
        "type": "video", "uri": "https://www.youtube.com/watch?v=abc", "resolution": "low",
        "processing": {"type": "static", "fps": 0.5, "end_offset": "3600s"},
    }
    assert body["input"][1] == {"type": "text", "text": "prompt text"}
    assert body["response_format"]["schema"] is prompt.SUMMARY_SCHEMA


def test_text_request_has_no_video_part():
    session = PostSession(Response(200, completed("{}")))
    GeminiClient(KEY, "m", session=session).summarize_text("p", "s", {})
    assert session.calls[0]["json"]["input"] == [{"type": "text", "text": "p"}]


@pytest.mark.parametrize(
    "status, code, kind",
    [
        (429, "quota_exceeded", gemini.DAILY_QUOTA),
        (429, "rate_limit_exceeded", gemini.RATE_LIMITED),
        (429, "too_many_requests", gemini.RATE_LIMITED),
        (429, None, gemini.RATE_LIMITED),
        (400, "invalid_argument", gemini.REJECTED),
        (416, None, gemini.REJECTED),
        (401, None, gemini.CONFIG),
        (402, None, gemini.CONFIG),
        (403, "permission_denied", gemini.CONFIG),
        (404, "not_found", gemini.MODEL_UNAVAILABLE),
        (500, None, gemini.SERVER),
        (503, "service_unavailable", gemini.SERVER),
        (408, None, gemini.SERVER),
    ],
)
def test_classification_table(status, code, kind):
    assert classify(status, code) == kind


# Real error answers of the API, captured on 14 Dec 2026: (status, code, Retry-After, message).
DAILY_LIMIT = (429, "too_many_requests", "67694", "Rate limit exceeded for model gemini-3.8-flash (limit: 20 requests per day on Free Tier). Please retry in 18h48m14s or upgrade your tier at https://aistudio.google.com/rate-limit.")
NOT_ON_FREE_TIER = (429, "too_many_requests", "66817", "Rate limit exceeded for model gemini-4-carbon (limit: 0 input tokens per minute on Free Tier). Please upgrade your tier at https://aistudio.google.com/rate-limit.")
RETIRED = (404, "not_found", None, "This model models/gemini-4-argon is no longer available to new users. Please update your code to use models/gemini-4-carbon for the latest features and improvements.")
BUSY = (503, "service_unavailable", "30", "gemini-3.8-flash is currently experiencing high demand, spikes in demand are usually temporary. Please try again later.")


@pytest.mark.parametrize(
    "captured, kind",
    [(DAILY_LIMIT, gemini.DAILY_QUOTA), (NOT_ON_FREE_TIER, gemini.MODEL_UNAVAILABLE), (RETIRED, gemini.MODEL_UNAVAILABLE), (BUSY, gemini.SERVER)],
)
def test_captured_answers_are_classified_through_the_client(captured, kind):
    status, code, retry_after, message = captured
    headers = {"Retry-After": retry_after} if retry_after else {}
    session = PostSession(Response(status, {"error": {"code": code, "message": message}}, headers=headers))
    with pytest.raises(GeminiError) as caught:
        GeminiClient(KEY, "m", session=session).summarize_text("p", "s", {})
    assert caught.value.kind == kind
    assert caught.value.retry_after_seconds == (int(retry_after) if retry_after else None)


def test_short_rate_limit_and_daily_limit_tell_apart():
    assert classify(429, "too_many_requests", "Rate limit exceeded. Please retry in 20s.", 20) == gemini.RATE_LIMITED
    assert classify(429, "too_many_requests", "", None) == gemini.RATE_LIMITED
    assert classify(429, "too_many_requests", "", gemini.LONG_WAIT_SECONDS) == gemini.RATE_LIMITED
    assert classify(429, "too_many_requests", "", gemini.LONG_WAIT_SECONDS + 1) == gemini.DAILY_QUOTA  # no "per day", but hours to wait
    assert classify(429, "too_many_requests", "limit: 20 requests PER DAY", None) == gemini.DAILY_QUOTA
    assert classify(429, "quota_exceeded", "", None) == gemini.DAILY_QUOTA


def test_message_and_retry_after_reach_classify():
    """The same code and status, told apart only by the message and the header."""
    def kind(message, headers):
        session = PostSession(Response(429, {"error": {"code": "too_many_requests", "message": message}}, headers=headers))
        with pytest.raises(GeminiError) as caught:
            GeminiClient(KEY, "m", session=session).summarize_text("p", "s", {})
        return caught.value.kind

    assert kind("slow down", {"Retry-After": "20"}) == gemini.RATE_LIMITED
    assert kind("slow down", {"Retry-After": "40000"}) == gemini.DAILY_QUOTA
    assert kind("limit: 20 requests per day", {}) == gemini.DAILY_QUOTA


def test_error_carries_code_and_retry_after():
    body = {"error": {"code": "service_unavailable", "message": "try later"}}
    session = PostSession(Response(503, body, headers={"Retry-After": "30"}))
    with pytest.raises(GeminiError) as caught:
        GeminiClient(KEY, "m", session=session).summarize_text("p", "s", {})
    error = caught.value
    assert (error.kind, error.http_status, error.code, error.retry_after_seconds) == (gemini.SERVER, 503, "service_unavailable", 30)


def test_retry_after_missing_or_date_is_none():
    for headers in ({}, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}):
        session = PostSession(Response(429, {"error": {"code": "rate_limit_exceeded", "message": "x"}}, headers=headers))
        with pytest.raises(GeminiError) as caught:
            GeminiClient(KEY, "m", session=session).summarize_text("p", "s", {})
        assert caught.value.kind == gemini.RATE_LIMITED and caught.value.retry_after_seconds is None


def test_timeout_and_connection_errors_are_server_kind_without_key():
    for exc, timed_out in ((requests.Timeout("slow"), True), (requests.ConnectionError("down"), False)):
        with pytest.raises(GeminiError) as caught:
            GeminiClient(KEY, "m", session=PostSession(exc)).summarize_text("p", "s", {})
        assert caught.value.kind == gemini.SERVER and KEY not in str(caught.value)
        assert caught.value.timed_out is timed_out


def test_default_timeout_is_180_seconds():
    session = PostSession(Response(200, completed("{}")))
    GeminiClient(KEY, "m", session=session).summarize_text("p", "s", {})
    assert session.calls[0]["timeout"] == 180
    assert step.make_client(KEY, "m")._timeout == 180


@pytest.mark.parametrize(
    "interaction",
    [
        completed("not json"),
        completed("[1, 2]"),
        {"status": "incomplete"},
        {"status": "completed", "steps": [{"type": "thought"}]},
    ],
)
def test_unusable_replies_are_bad_output(interaction):
    with pytest.raises(GeminiError) as caught:
        GeminiClient(KEY, "m", session=PostSession(Response(200, interaction))).summarize_text("p", "s", {})
    assert caught.value.kind == gemini.BAD_OUTPUT


def test_failed_interaction_is_server_kind():
    interaction = {"status": "failed", "errors": [{"message": "boom"}]}
    with pytest.raises(GeminiError) as caught:
        GeminiClient(KEY, "m", session=PostSession(Response(200, interaction))).summarize_text("p", "s", {})
    assert caught.value.kind == gemini.SERVER
