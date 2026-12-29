import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import contributors as api


def item(number, login, merged=True):
    return dict(
        number=number,
        user={"login": login, "type": "User"},
        labels=[{"name": "WoCs"}],
        pull_request={"merged_at": "2026-01-01" if merged else None},
    )


def test_avatar_for_author_and_zero_score_assignee():
    pr = item(1, "Alex")
    avatar = "https://avatars.githubusercontent.com/u/42?v=4"
    pr["user"]["avatar_url"] = avatar
    pr["assignees"] = [
        {"type": "User", "login": "Bea", "avatar_url": avatar + "&s=32"},
        {"type": "User", "login": "Cal", "avatar_url": "https://example.org/untrusted"},
    ]
    author, assignee, unknown = api.standings([pr, item(2, "alex")])
    assert author["avatar_url"] == avatar
    assert assignee["avatar_url"] == avatar + "&s=32"
    assert "avatar_url" not in unknown


def test_wocs_ranking():
    issue = item(9, "Alex")
    del issue["pull_request"]
    issue["assignees"] = [{"login": "Zoe", "type": "User"}]
    rows = api.standings(
        [
            issue,
            item(1, "Chris"),
            item(1, "CHRIS"),
            item(2, "chris"),
            item(3, "ben"),
            item(4, "amy"),
            item(5, "Jo", False),
            item(6, "renovate[bot]"),
            dict(item(7, "Other"), labels=[]),
            dict(item(8, "bot"), user={"type": "Bot", "login": "robot"}),
            dict(item(10, "gone"), user=None),
        ]
    )
    assert [(r["login"], r["merged"]) for r in rows] == [
        ("Chris", 2),
        ("amy", 1),
        ("ben", 1),
        ("Alex", 0),
        ("Jo", 0),
        ("Zoe", 0),
    ]


@pytest.mark.asyncio
async def test_pages_cache_and_rate_limit(monkeypatch):
    now = 0
    monkeypatch.setattr(api, "monotonic", lambda: now)
    pages = []

    def respond(request):
        assert request.url.params["labels"] == "wocs"
        page = int(request.url.params["page"])
        pages.append(page)
        if len(pages) == 3:
            return httpx.Response(429, headers={"Retry-After": "120"})
        if page == 1:
            return httpx.Response(
                200,
                json=[item(1, "a")],
                headers={"Link": f'<{api.ISSUES}?page=2>; rel="next"'},
            )
        return httpx.Response(200, json=[item(1, "a"), item(2, "b")])

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    cache = api.Leaderboard()
    first, second = await asyncio.gather(cache.get(), cache.get())
    assert first == second
    assert [r["merged"] for r in first["contributors"]] == [1, 1]
    assert pages == [1, 2]
    now = api.TTL
    assert await cache.get() == {**first, "stale": True}
    now += 119
    assert (await cache.get())["stale"]
    assert pages == [1, 2, 1]
    now += 1
    assert not (await cache.get())["stale"]
    assert pages == [1, 2, 1, 1, 2]


def test_cold_failure_is_sanitized_and_cached(monkeypatch):
    fetch = AsyncMock(side_effect=httpx.ReadTimeout("private details"))
    monkeypatch.setattr(api, "fetch_standings", fetch)
    monkeypatch.setattr(api, "board", api.Leaderboard())
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    with TestClient(app) as client:
        for _ in range(2):
            response = client.get("/api/contributors")
            assert response.status_code == 503
            assert "private" not in response.text
            assert int(response.headers["retry-after"]) > 0
    fetch.assert_awaited_once()
