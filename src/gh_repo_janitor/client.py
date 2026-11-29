"""Small, dependency-light GitHub REST client with pagination and rate-limit handling."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx

from . import __version__

log = logging.getLogger(__name__)

DEFAULT_API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
_LINK_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


class GitHubError(Exception):
    """Base error for everything the client raises."""


class AuthError(GitHubError):
    """Missing or rejected credentials."""


class RateLimitError(GitHubError):
    """Rate limited and waiting would exceed the configured maximum."""


class APIError(GitHubError):
    """A non-success response from the GitHub API."""

    def __init__(self, status: int, method: str, path: str, message: str) -> None:
        super().__init__(f"{method} {path} -> HTTP {status}: {message}")
        self.status = status
        self.method = method
        self.path = path
        self.message = message


def token_from_env(env: dict[str, str] | None = None) -> str:
    """Read the token from GITHUB_TOKEN. The token is never logged or printed."""
    source = os.environ if env is None else env
    token = source.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise AuthError(
            "GITHUB_TOKEN is not set. Export a personal access token "
            "(see 'Token permissions' in the README), e.g. `export GITHUB_TOKEN=...`."
        )
    return token


def _next_link(header: str | None) -> str | None:
    if not header:
        return None
    match = _LINK_NEXT.search(header)
    return match.group(1) if match else None


def _error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:200] or response.reason_phrase
    if isinstance(data, dict) and isinstance(data.get("message"), str):
        return str(data["message"])
    return response.reason_phrase


class GitHubClient:
    """Synchronous GitHub REST client.

    * Follows ``Link: rel="next"`` pagination.
    * Waits for primary rate limits (``x-ratelimit-remaining: 0``) until ``x-ratelimit-reset``.
    * Honours ``retry-after`` for secondary rate limits, else backs off exponentially from 60s.
    * Retries 5xx responses a few times with exponential backoff.
    """

    def __init__(
        self,
        token: str,
        *,
        base_url: str | None = None,
        transport: httpx.BaseTransport | None = None,
        max_retries: int = 4,
        max_wait: float = 900.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        timeout: float = 30.0,
    ) -> None:
        if not token:
            raise AuthError("A GitHub token is required.")
        self.base_url = (base_url or os.environ.get("GITHUB_API_URL") or DEFAULT_API_URL).rstrip(
            "/"
        )
        self.max_retries = max_retries
        self.max_wait = max_wait
        self._sleep = sleep
        self._clock = clock
        self.request_count = 0
        self._http = httpx.Client(
            base_url=self.base_url,
            transport=transport,
            timeout=timeout,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": f"gh-repo-janitor/{__version__}",
            },
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ core

    def _rate_limit_wait(self, response: httpx.Response, attempt: int) -> float | None:
        """Return seconds to wait if the response is a rate limit, else None."""
        if response.status_code not in (403, 429):
            return None
        headers = response.headers
        remaining = headers.get("x-ratelimit-remaining")
        retry_after = headers.get("retry-after")
        message = _error_message(response).lower()
        if retry_after is not None:
            try:
                return max(float(retry_after), 1.0)
            except ValueError:
                return 60.0
        if remaining == "0":
            reset = headers.get("x-ratelimit-reset")
            try:
                return max(float(reset or 0) - self._clock(), 0.0) + 1.0
            except ValueError:
                return 60.0
        if "rate limit" in message:
            return 60.0 * 2.0**attempt
        return None

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> httpx.Response:
        """Send a request, retrying on rate limits and server errors."""
        attempt = 0
        while True:
            self.request_count += 1
            try:
                response = self._http.request(method, path, params=params, json=json)
            except httpx.TransportError as exc:
                if attempt >= self.max_retries:
                    raise GitHubError(f"{method} {path} failed: {exc}") from exc
                delay = 2.0**attempt
                log.warning("network error on %s %s, retrying in %.0fs", method, path, delay)
                self._sleep(delay)
                attempt += 1
                continue

            if response.status_code < 400:
                return response

            wait = self._rate_limit_wait(response, attempt)
            if wait is not None:
                if attempt >= self.max_retries:
                    raise RateLimitError(f"Still rate limited after {attempt} retries on {path}.")
                if wait > self.max_wait:
                    raise RateLimitError(
                        f"Rate limited; reset is {wait:.0f}s away (max wait {self.max_wait:.0f}s)."
                    )
                log.warning("rate limited on %s, waiting %.0fs", path, wait)
                self._sleep(wait)
                attempt += 1
                continue

            if response.status_code >= 500 and attempt < self.max_retries:
                delay = 2.0**attempt
                log.warning("HTTP %s on %s, retrying in %.0fs", response.status_code, path, delay)
                self._sleep(delay)
                attempt += 1
                continue

            if response.status_code == 401:
                raise AuthError("GitHub rejected the token (HTTP 401). Check GITHUB_TOKEN.")
            raise APIError(response.status_code, method, path, _error_message(response))

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self.request("GET", path, params=params).json()

    def patch(self, path: str, json: Any) -> Any:
        return self.request("PATCH", path, json=json).json()

    def post(self, path: str, json: Any) -> Any:
        return self.request("POST", path, json=json).json()

    def delete(self, path: str) -> None:
        self.request("DELETE", path)

    def paginate(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        items_key: str | None = None,
        limit: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield items across all pages.

        ``items_key`` handles endpoints that wrap lists, e.g. ``workflow_runs`` or ``artifacts``.
        """
        query: dict[str, Any] | None = {"per_page": 100, **(params or {})}
        url: str = path
        yielded = 0
        while True:
            response = self.request("GET", url, params=query)
            data = response.json()
            items = data.get(items_key, []) if items_key and isinstance(data, dict) else data
            if not isinstance(items, list):
                raise GitHubError(f"Unexpected response shape from {path}.")
            for item in items:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            next_url = _next_link(response.headers.get("link"))
            if not next_url:
                return
            if not next_url.startswith(self.base_url + "/"):
                # Never send the token to a host other than the configured API.
                raise GitHubError(f"Refusing to follow pagination link to {next_url!r}.")
            # The next link already carries every query parameter.
            url = next_url
            query = None
