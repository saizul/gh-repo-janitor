from __future__ import annotations

import httpx
import pytest

from gh_repo_janitor.client import (
    API_VERSION,
    APIError,
    AuthError,
    GitHubClient,
    GitHubError,
    RateLimitError,
    _next_link,
    token_from_env,
)

from .conftest import API, FAKE_TOKEN, FakeGitHub


def test_token_from_env_reads_github_token() -> None:
    assert token_from_env({"GITHUB_TOKEN": f" {FAKE_TOKEN} "}) == FAKE_TOKEN


def test_token_from_env_missing_raises_without_leaking() -> None:
    with pytest.raises(AuthError, match="GITHUB_TOKEN is not set"):
        token_from_env({"GH_TOKEN": "ignored"})


def test_empty_token_rejected() -> None:
    with pytest.raises(AuthError):
        GitHubClient("")


def test_sends_standard_headers(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/user", {"login": "me"})
    client.get("/user")
    req = fake.calls[0]
    assert req.headers["authorization"] == f"Bearer {FAKE_TOKEN}"
    assert req.headers["accept"] == "application/vnd.github+json"
    assert req.headers["x-github-api-version"] == API_VERSION
    assert req.headers["user-agent"].startswith("gh-repo-janitor/")


def test_base_url_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_API_URL", "https://ghe.example.com/api/v3/")
    c = GitHubClient(FAKE_TOKEN)
    assert c.base_url == "https://ghe.example.com/api/v3"
    c.close()


def test_next_link_parsing() -> None:
    header = (
        '<https://api.github.com/x?page=2>; rel="next", '
        '<https://api.github.com/x?page=5>; rel="last"'
    )
    assert _next_link(header) == "https://api.github.com/x?page=2"
    assert _next_link('<https://api.github.com/x?page=1>; rel="prev"') is None
    assert _next_link(None) is None


def test_paginate_follows_links(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages("/repos/acme/app/labels", [[{"name": "a"}, {"name": "b"}], [{"name": "c"}]])
    names = [x["name"] for x in client.paginate("/repos/acme/app/labels")]
    assert names == ["a", "b", "c"]
    assert fake.calls[0].url.params["per_page"] == "100"
    assert len(fake.calls) == 2


def test_paginate_with_items_key(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages(
        "/repos/acme/app/actions/artifacts",
        [{"total_count": 3, "artifacts": [{"id": 1}, {"id": 2}]}, {"artifacts": [{"id": 3}]}],
    )
    ids = [
        a["id"] for a in client.paginate("/repos/acme/app/actions/artifacts", items_key="artifacts")
    ]
    assert ids == [1, 2, 3]


def test_paginate_limit_stops_early(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_pages("/x", [[{"i": 1}, {"i": 2}], [{"i": 3}]])
    assert len(list(client.paginate("/x", limit=2))) == 2
    assert len(fake.calls) == 1


def test_paginate_refuses_foreign_host(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add_handler(
        "GET",
        "/x",
        lambda r: httpx.Response(
            200,
            json=[{"i": 1}],
            headers={"link": '<https://evil.example.com/x?page=2>; rel="next"'},
        ),
    )
    with pytest.raises(GitHubError, match="Refusing"):
        list(client.paginate("/x"))


def test_paginate_bad_shape(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/x", {"not": "a list"})
    with pytest.raises(GitHubError, match="Unexpected"):
        list(client.paginate("/x"))


def test_primary_rate_limit_waits_until_reset(
    client: GitHubClient, fake: FakeGitHub, sleeps: list[float]
) -> None:
    responses = iter(
        [
            httpx.Response(
                403,
                json={"message": "API rate limit exceeded"},
                headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1000030"},
            ),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    fake.add_handler("GET", "/x", lambda r: next(responses))
    assert client.get("/x") == {"ok": True}
    assert sleeps == [31.0]


def test_secondary_rate_limit_honours_retry_after(
    client: GitHubClient, fake: FakeGitHub, sleeps: list[float]
) -> None:
    responses = iter(
        [
            httpx.Response(429, json={"message": "secondary"}, headers={"retry-after": "7"}),
            httpx.Response(200, json={}),
        ]
    )
    fake.add_handler("GET", "/x", lambda r: next(responses))
    client.get("/x")
    assert sleeps == [7.0]


def test_secondary_rate_limit_without_headers_backs_off(
    client: GitHubClient, fake: FakeGitHub, sleeps: list[float]
) -> None:
    responses = iter(
        [
            httpx.Response(403, json={"message": "You have exceeded a secondary rate limit"}),
            httpx.Response(403, json={"message": "You have exceeded a secondary rate limit"}),
            httpx.Response(200, json={}),
        ]
    )
    fake.add_handler("GET", "/x", lambda r: next(responses))
    client.get("/x")
    assert sleeps == [60.0, 120.0]


def test_rate_limit_wait_too_long_raises(fake: FakeGitHub, sleeps: list[float]) -> None:
    c = GitHubClient(
        FAKE_TOKEN,
        base_url=API,
        transport=httpx.MockTransport(fake.handle),
        sleep=sleeps.append,
        clock=lambda: 0.0,
        max_wait=10,
    )
    fake.add(
        "GET",
        "/x",
        {"message": "rate limit"},
        status=403,
        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "5000"},
    )
    with pytest.raises(RateLimitError, match="max wait"):
        c.get("/x")
    assert sleeps == []


def test_rate_limit_gives_up_after_retries(
    client: GitHubClient, fake: FakeGitHub, sleeps: list[float]
) -> None:
    fake.add("GET", "/x", {"message": "slow down"}, status=429, headers={"retry-after": "1"})
    with pytest.raises(RateLimitError):
        client.get("/x")
    assert len(sleeps) == client.max_retries


def test_plain_403_is_not_retried(
    client: GitHubClient, fake: FakeGitHub, sleeps: list[float]
) -> None:
    fake.add("DELETE", "/x", {"message": "Resource not accessible by integration"}, status=403)
    with pytest.raises(APIError) as info:
        client.delete("/x")
    assert info.value.status == 403
    assert "not accessible" in str(info.value)
    assert sleeps == []


def test_server_error_retried_then_succeeds(
    client: GitHubClient, fake: FakeGitHub, sleeps: list[float]
) -> None:
    responses = iter([httpx.Response(502), httpx.Response(200, json={"a": 1})])
    fake.add_handler("GET", "/x", lambda r: next(responses))
    assert client.get("/x") == {"a": 1}
    assert sleeps == [1.0]


def test_network_error_retried(client: GitHubClient, fake: FakeGitHub, sleeps: list[float]) -> None:
    state = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, json={})

    fake.add_handler("GET", "/x", handler)
    client.get("/x")
    assert sleeps == [1.0]


def test_401_raises_auth_error(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/user", {"message": "Bad credentials"}, status=401)
    with pytest.raises(AuthError, match="401"):
        client.get("/user")


def test_404_raises_api_error_with_message(client: GitHubClient, fake: FakeGitHub) -> None:
    with pytest.raises(APIError, match="Not Found"):
        client.get("/repos/acme/nope")


def test_error_never_contains_token(client: GitHubClient, fake: FakeGitHub) -> None:
    fake.add("GET", "/x", {"message": "nope"}, status=422)
    with pytest.raises(APIError) as info:
        client.get("/x")
    assert FAKE_TOKEN not in str(info.value)


def test_request_count_and_context_manager(fake: FakeGitHub) -> None:
    fake.add("GET", "/x", {})
    with GitHubClient(FAKE_TOKEN, base_url=API, transport=httpx.MockTransport(fake.handle)) as c:
        c.get("/x")
        c.get("/x")
        assert c.request_count == 2
