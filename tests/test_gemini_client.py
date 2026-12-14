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


# Real answers for videos the API cannot open, and for bad keys, captured on 14 Dec 2026.
# The "details" lists of the key answers are left out here.
REMOVED_VIDEO = (403, {"error": {"message": "The caller does not have permission", "code": "permission_denied"}})
LIVE_STREAM = (400, {"error": {"message": "The YouTube video cannot be processed: no supported video format is available for it.", "code": "invalid_request"}})
REJECTED_KEY = (401, [{"error": {"code": 401, "message": "API key not valid. Please pass a valid API key.", "status": "UNAUTHENTICATED", "details": []}}])
EMPTY_KEY = (403, [{"error": {"code": 403, "message": "Permission denied on the service.", "status": "PERMISSION_DENIED", "details": []}}])


def video_error(status, body):
    """The GeminiError a video request gets for this answer."""
    session = PostSession(Response(status, body))
    with pytest.raises(GeminiError) as caught:
        GeminiClient(KEY, "m", session=session).summarize_video("https://www.youtube.com/watch?v=abc", "p", "s", {}, fps=1.0)
    return caught.value


def text_error(status, body):
    """The GeminiError a text request gets for this answer."""
    session = PostSession(Response(status, body))
    with pytest.raises(GeminiError) as caught:
        GeminiClient(KEY, "m", session=session).summarize_text("p", "s", {})
    return caught.value


def test_measured_video_answers_are_video_unavailable():
    for status, body in (REMOVED_VIDEO, LIVE_STREAM):
        error = video_error(status, body)
        assert error.kind == gemini.VIDEO_UNAVAILABLE and error.http_status == status
    # An upcoming premiere gets the same 403 body as a removed video.
    assert classify(403, "permission_denied", "The caller does not have permission", None, has_video=True) == gemini.VIDEO_UNAVAILABLE


def test_the_same_403_without_a_video_is_a_setup_problem():
    status, body = REMOVED_VIDEO
    assert text_error(status, body).kind == gemini.CONFIG
    assert classify(403, "permission_denied", "The caller does not have permission") == gemini.CONFIG


def test_404_with_a_video_tells_a_retired_model_from_a_missing_video():
    _, _, _, retired_message = RETIRED
    assert classify(404, "not_found", retired_message, None, has_video=True) == gemini.MODEL_UNAVAILABLE
    assert classify(404, "not_found", "Requested entity was not found.", None, has_video=True) == gemini.VIDEO_UNAVAILABLE
    assert classify(404, "not_found", "Requested entity was not found.") == gemini.MODEL_UNAVAILABLE


def test_other_refusals_with_a_video_stay_rejected():
    assert classify(400, "invalid_argument", "Request contains an invalid argument.", None, has_video=True) == gemini.REJECTED
    assert classify(416, None, "", None, has_video=True) == gemini.REJECTED
    assert classify(401, None, "", None, has_video=True) == gemini.CONFIG
    assert classify(402, None, "", None, has_video=True) == gemini.CONFIG


def test_measured_key_answers_in_a_list_body_are_config():
    error = text_error(*REJECTED_KEY)
    assert error.kind == gemini.CONFIG and str(error).startswith("API key not valid.")
    assert error.code == "UNAUTHENTICATED"  # the numeric code is not a string, so the status is used
    assert text_error(*EMPTY_KEY).kind == gemini.CONFIG


@pytest.mark.parametrize(
    "body, message",
    [
        ([{"error": {"code": "not_found", "message": "gone"}}], "gone"),
        ([], "HTTP 500"),
        ([1, 2], "HTTP 500"),
        ({"error": "plain text error"}, "plain text error"),
        ("just a string", "HTTP 500"),
        (42, "HTTP 500"),
        ({"error": None}, "HTTP 500"),
        ({"something": "else"}, "HTTP 500"),
        (None, "HTTP 500"),  # not JSON at all
    ],
)
def test_odd_error_bodies_never_raise_anything_but_gemini_error(body, message):
    error = text_error(500, body)
    assert error.kind == gemini.SERVER and str(error) == message


def test_odd_reply_shapes_are_read_without_crashing():
    interaction = completed('{"tldr": "x"}')
    interaction["steps"] = [None, "text", *interaction["steps"]]
    interaction["steps"][-1]["content"].insert(0, None)
    interaction["usage"] = {"total_input_tokens": {"nested": 1}, "total_output_tokens": True, "total_tokens": "12"}
    data, usage = GeminiClient(KEY, "m", session=PostSession(Response(200, interaction))).summarize_text("p", "s", {})
    assert data == {"tldr": "x"}
    assert (usage.input_tokens, usage.output_tokens, usage.total_tokens) == (0, 0, 0)
    interaction["usage"] = {"total_input_tokens": 10**400, "total_tokens": float("inf")}  # too big for a float
    _, usage = GeminiClient(KEY, "m", session=PostSession(Response(200, interaction))).summarize_text("p", "s", {})
    assert (usage.input_tokens, usage.total_tokens) == (10**400, 0)
    interaction["usage"] = "not a dict"
    _, usage = GeminiClient(KEY, "m", session=PostSession(Response(200, interaction))).summarize_text("p", "s", {})
    assert usage.total_tokens == 0


def test_steps_with_only_null_have_no_text():
    interaction = {"status": "completed", "steps": [None]}
    with pytest.raises(GeminiError) as caught:
        GeminiClient(KEY, "m", session=PostSession(Response(200, interaction))).summarize_text("p", "s", {})
    assert caught.value.kind == gemini.BAD_OUTPUT


@pytest.mark.parametrize(
    "failure, busy",
    [
        (GeminiError(gemini.RATE_LIMITED, "slow down", http_status=429), True),
        (GeminiError(gemini.SERVER, "overloaded", http_status=503), True),
        (GeminiError(gemini.SERVER, "internal", http_status=500), False),
        (GeminiError(gemini.SERVER, "slow", timed_out=True), False),
        (GeminiError(gemini.SERVER, "Could not reach Gemini: ConnectionError"), False),
        (GeminiError(gemini.SERVER, "Interaction ended with status 'failed'."), False),
        (GeminiError(gemini.REJECTED, "no", http_status=400), False),
        (GeminiError(gemini.DAILY_QUOTA, "per day", http_status=429), False),
    ],
)
def test_busy_means_the_service_was_overloaded(failure, busy):
    assert failure.busy is busy
