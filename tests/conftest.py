from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from gh_repo_janitor.client import GitHubClient

API = "https://api.github.com"
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
# Assembled from pieces so secret scanners do not flag a fake value.
FAKE_TOKEN = "test" + "-" + "token" + "-" + "0" * 8

Handler = Callable[[httpx.Request], httpx.Response]


def ago(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")


class FakeGitHub:
    """Tiny in-memory router used as an httpx transport."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Any] = {}
        self.calls: list[httpx.Request] = []

    def add(
        self,
        method: str,
        path: str,
        body: Any = None,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.routes[(method, path)] = (status, body, headers or {})

    def add_pages(self, path: str, pages: list[Any]) -> None:
        """Serve ``pages`` as page=1..n with Link headers."""
        self.routes[("GET", path)] = ("pages", pages)

    def add_handler(self, method: str, path: str, handler: Handler) -> None:
        self.routes[(method, path)] = ("handler", handler)

    def paths(self, method: str | None = None) -> list[str]:
        return [r.url.path for r in self.calls if method is None or r.method == method]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        key = (request.method, request.url.raw_path.decode().split("?")[0])
        route = self.routes.get(key)
        if route is None:
            key = (request.method, request.url.path)
            route = self.routes.get(key)
        if route is None:
            return httpx.Response(404, json={"message": "Not Found"})
        if route[0] == "handler":
            return route[1](request)  # type: ignore[no-any-return]
        if route[0] == "pages":
            pages = route[1]
            page = int(request.url.params.get("page", "1"))
            headers = {}
            if page < len(pages):
                nxt = request.url.copy_merge_params({"page": str(page + 1)})
                headers["link"] = f'<{nxt}>; rel="next"'
            return httpx.Response(200, json=pages[page - 1], headers=headers)
        status, body, headers = route
        if status == 204:
            return httpx.Response(204, headers=headers)
        return httpx.Response(
            status,
            content=json.dumps(body).encode(),
            headers={**headers, "content-type": "application/json"},
        )


@pytest.fixture
def fake() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def client(fake: FakeGitHub, sleeps: list[float]) -> GitHubClient:
    return GitHubClient(
        FAKE_TOKEN,
        base_url=API,
        transport=httpx.MockTransport(fake.handle),
        sleep=sleeps.append,
        clock=lambda: 1_000_000.0,
    )


def repo_json(name: str, owner: str = "acme", **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": name,
        "full_name": f"{owner}/{name}",
        "owner": {"login": owner},
        "default_branch": "main",
        "archived": False,
        "fork": False,
        "disabled": False,
        "private": False,
        "description": "A repo",
        "license": {"spdx_id": "MIT"},
        "topics": ["tool"],
        "pushed_at": ago(5),
        "open_issues_count": 0,
    }
    data.update(extra)
    return data


def pr_json(
    number: int,
    ref: str,
    *,
    updated_days: float = 1,
    merged: bool = False,
    sha: str = "abc",
    owner_repo: str = "acme/app",
    **extra: Any,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "number": number,
        "title": f"PR {number}",
        "updated_at": ago(updated_days),
        "draft": False,
        "labels": [],
        "html_url": f"https://github.com/{owner_repo}/pull/{number}",
        "merged_at": ago(updated_days) if merged else None,
        "head": {"ref": ref, "sha": sha, "repo": {"full_name": owner_repo}},
    }
    data.update(extra)
    return data
