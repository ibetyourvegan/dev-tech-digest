"""Small client for the Gemini Interactions API, using plain HTTP.

Why no SDK: the request is one small JSON body, and we need the raw HTTP answer to tell
"slow down for a minute" apart from "this model's free day is used up". The API sends the same
429 and the same error code for both; only the message ("per day") and the Retry-After header
(hours instead of seconds) tell them apart, so classify() looks at all three.
Each failure is turned into a GeminiError with a `kind`, so the caller decides what to do
without knowing HTTP details.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import requests

API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"

# Failure kinds. The summarize step maps each one to a card status and a next action.
DAILY_QUOTA = "daily_quota"    # this model's free daily quota is used up: skip it until the quota day rolls over
RATE_LIMITED = "rate_limited"  # per-minute limit: wait a little, then try again
SERVER = "server"              # 5xx, timeout or dropped connection: try another model, or a later run
REJECTED = "rejected"          # 400: this request cannot be processed (often: this video)
MODEL_UNAVAILABLE = "model_unavailable"  # this model cannot be used with our key: retired, unknown, or not on the free tier
CONFIG = "config"              # bad key or no permission: a person has to fix it
BAD_OUTPUT = "bad_output"      # the model answered, but not with usable JSON

# A per-minute limit never asks us to wait this long; a longer Retry-After means the day is used up.
LONG_WAIT_SECONDS = 15 * 60

# A 6 minute video took about 20 s when measured; 180 s leaves room for long videos and busy hours.
DEFAULT_TIMEOUT_SECONDS = 180.0

log = logging.getLogger(__name__)


class GeminiError(Exception):
    """A failed call, already classified."""

    def __init__(
        self,
        kind: str,
        message: str,
        http_status: int | None = None,
        code: str | None = None,
        retry_after_seconds: int | None = None,
        timed_out: bool = False,
    ):
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status
        self.code = code
        # How long the API asked us to wait (Retry-After header), when it said so.
        self.retry_after_seconds = retry_after_seconds
        # A SERVER failure where Gemini did not answer within our timeout. Kept apart from a 503,
        # because waiting another full timeout in the same run costs too much of the run's time.
        self.timed_out = timed_out


@dataclass
class Usage:
    """Token counts reported by the API, kept so cost per video is visible in the logs."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


class GeminiClient:
    def __init__(self, api_key: str, model: str, session: requests.Session | None = None, timeout: float = DEFAULT_TIMEOUT_SECONDS):
        self.model = model
        self._api_key = api_key
        self._session = session or requests.Session()
        self._timeout = timeout

    def summarize_video(
        self,
        video_url: str,
        prompt: str,
        system_instruction: str,
        schema: dict[str, Any],
        *,
        fps: float,
        end_offset_seconds: int | None = None,
    ) -> tuple[dict[str, Any], Usage]:
        """Send the YouTube URL itself to the model and get the summary JSON back.

        The model reads the audio and sampled frames, so no captions are needed.
        `fps` and `end_offset_seconds` are our cost controls for long videos.
        """
        processing: dict[str, Any] = {"type": "static", "fps": fps}
        if end_offset_seconds:
            processing["end_offset"] = f"{int(end_offset_seconds)}s"
        video_part = {"type": "video", "uri": video_url, "resolution": "low", "processing": processing}
        return self._ask([video_part, {"type": "text", "text": prompt}], system_instruction, schema)

    def summarize_text(self, prompt: str, system_instruction: str, schema: dict[str, Any]) -> tuple[dict[str, Any], Usage]:
        """Text-only call, used for the description fallback and the daily digest."""
        return self._ask([{"type": "text", "text": prompt}], system_instruction, schema)

    # ---- internals -------------------------------------------------------------------

    def _ask(self, parts: list[dict[str, Any]], system_instruction: str, schema: dict[str, Any]) -> tuple[dict[str, Any], Usage]:
        body = {
            "model": self.model,
            "system_instruction": system_instruction,
            "input": parts,
            "response_format": {"type": "text", "mime_type": "application/json", "schema": schema},
            "store": False,  # one-shot calls: nothing needs to be kept on Google's side
        }
        interaction = self._post(body)
        text = _output_text(interaction)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise GeminiError(BAD_OUTPUT, f"Model reply was not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise GeminiError(BAD_OUTPUT, "Model reply was JSON but not an object")
        return data, _usage(interaction)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"x-goog-api-key": self._api_key, "Content-Type": "application/json"}
        try:
            response = self._session.post(API_URL, headers=headers, json=body, timeout=self._timeout)
        except requests.Timeout as exc:
            raise GeminiError(SERVER, "Gemini did not answer in time", timed_out=True) from exc
        except requests.RequestException as exc:
            # str(exc) can contain the URL but never the key: the key travels in a header.
            raise GeminiError(SERVER, f"Could not reach Gemini: {type(exc).__name__}") from exc

        if response.status_code == 200:
            try:
                return response.json()
            except ValueError as exc:
                raise GeminiError(SERVER, "Gemini returned a 200 that was not JSON") from exc
        raise _error_from_response(response)


def _error_from_response(response: requests.Response) -> GeminiError:
    """Turn an HTTP error into a classified GeminiError."""
    code, message = None, ""
    try:
        error = response.json().get("error", {})
        code = error.get("code") if isinstance(error.get("code"), str) else error.get("status")
        message = str(error.get("message", ""))
    except ValueError:
        message = response.text[:200]
    status = response.status_code
    retry_after = _retry_after(response)
    return GeminiError(
        classify(status, code, message, retry_after),
        message[:300] or f"HTTP {status}",
        http_status=status,
        code=code,
        retry_after_seconds=retry_after,
    )


def _retry_after(response: requests.Response) -> int | None:
    """Seconds from a `Retry-After: 30` header. The HTTP-date form is rare here and is ignored."""
    headers = getattr(response, "headers", None) or {}
    raw = str(headers.get("Retry-After") or headers.get("retry-after") or "").strip()
    return int(raw) if raw.isdigit() else None


def classify(http_status: int, code: str | None, message: str = "", retry_after_seconds: int | None = None) -> str:
    """Map an HTTP error (status, API error code, message, Retry-After seconds) to one of our failure kinds."""
    code = (code or "").lower()
    if http_status == 429:
        # The API answers every limit with 429 `too_many_requests`, the per-minute one and the
        # daily one alike. "(limit: 0 " means the model is not on the free tier at all. The daily
        # limit says "per day" and asks us to wait for hours; a per-minute limit never asks us to
        # wait a quarter of an hour, so a long Retry-After also means the day is used up.
        # A `quota_exceeded` code is still read as the daily limit, in case the API sends it.
        if "(limit: 0 " in message:
            return MODEL_UNAVAILABLE
        long_wait = retry_after_seconds is not None and retry_after_seconds > LONG_WAIT_SECONDS
        if code == "quota_exceeded" or "per day" in message.lower() or long_wait:
            return DAILY_QUOTA
        return RATE_LIMITED
    if http_status == 404:
        return MODEL_UNAVAILABLE  # a retired or unknown model name
    if http_status in (401, 402, 403):
        return CONFIG
    if http_status in (400, 416):
        return REJECTED
    return SERVER  # 408, 499, 5xx and anything unexpected: worth another try later


def _output_text(interaction: dict[str, Any]) -> str:
    """Pull the model's text out of a finished interaction."""
    status = interaction.get("status")
    if status == "incomplete":
        raise GeminiError(BAD_OUTPUT, "Model reply was cut off before it finished")
    if status != "completed":
        errors = interaction.get("errors") or []
        detail = "; ".join(str(e.get("message", "")) for e in errors if isinstance(e, dict))[:300]
        raise GeminiError(SERVER, f"Interaction ended with status {status!r}. {detail}".strip())
    chunks: list[str] = []
    for step in interaction.get("steps") or []:
        if step.get("type") != "model_output":
            continue
        for part in step.get("content") or []:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                chunks.append(part["text"])
    if not chunks:
        raise GeminiError(BAD_OUTPUT, "Model reply had no text")
    return "".join(chunks)


def _usage(interaction: dict[str, Any]) -> Usage:
    usage = interaction.get("usage") or {}
    return Usage(
        input_tokens=int(usage.get("total_input_tokens") or 0),
        output_tokens=int(usage.get("total_output_tokens") or 0),
        total_tokens=int(usage.get("total_tokens") or 0),
    )
