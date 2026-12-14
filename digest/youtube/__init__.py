"""YouTube fetching: the public feed (rss.py), the Data API (api.py) and the choice between them (fetch.py).

This file holds the small HTTP helper both paths share, so the retry and error rules live in one place.
"""

import time

import requests

USER_AGENT = "DevTechDigest/1.0 (hourly digest of developer YouTube channels; python-requests)"
RETRY_PAUSE_SECONDS = 2.0


class FetchError(Exception):
    """A channel could not be fetched on this path. The message is short and safe to show."""


def make_session() -> requests.Session:
    """One session for the whole run: connection reuse and an honest User-Agent."""
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    return session


def http_get(session, url: str, params: dict, timeout: float) -> requests.Response:
    """GET with at most one retry on a timeout or a 5xx answer.

    Error messages never include the URL or params, because the API key travels in the params.
    Callers look at the status code of the returned response themselves.
    """
    for attempt in (1, 2):
        try:
            response = session.get(url, params=params, timeout=timeout)
        except requests.Timeout:
            if attempt == 1:
                time.sleep(RETRY_PAUSE_SECONDS)
                continue
            raise FetchError("YouTube did not answer in time") from None
        except requests.RequestException as error:
            raise FetchError(f"network error ({type(error).__name__})") from None
        if response.status_code >= 500 and attempt == 1:
            time.sleep(RETRY_PAUSE_SECONDS)
            continue
        return response
    raise AssertionError("unreachable")  # the loop always returns or raises
