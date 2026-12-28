"""Public WOCS standings from labelled issues and pull requests."""

import asyncio
import os
from datetime import datetime, timezone
from time import monotonic, time

import httpx
from fastapi import APIRouter, HTTPException

router = APIRouter()
ISSUES = "https://api.github.com/repos/nem-web/smart-attendance/issues"
TTL = 600


def standings(items):
    users = {}
    merged = set()
    for item in items:
        if not any(label["name"].casefold() == "wocs" for label in item["labels"]):
            continue
        # Assignees and authors of labelled work participate even before a merge.
        for person in [item.get("user"), *item.get("assignees", [])]:
            if not person or person.get("type") != "User":
                continue
            login = person["login"]
            if login.casefold().endswith("[bot]") or login == "ghost":
                continue
            row = users.setdefault(login.casefold(), {"login": login, "merged": 0})
            avatar = person.get("avatar_url")
            if isinstance(avatar, str) and avatar.startswith(
                "https://avatars.githubusercontent.com/"
            ):
                row["avatar_url"] = avatar
            if (
                person is item.get("user")
                and item.get("pull_request", {}).get("merged_at")
                and item["number"] not in merged
            ):
                merged.add(item["number"])
                row["merged"] += 1
    return sorted(
        users.values(), key=lambda row: (-row["merged"], row["login"].casefold())
    )


async def fetch_standings():
    headers = {"Accept": "application/vnd.github+json"}
    if token := os.getenv("WOCS_GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    # GitHub includes pull_request.merged_at in the issues feed. Paginate the
    # filtered collection in creation order without fetching individual PRs.
    params = dict(
        labels="wocs",
        state="all",
        sort="created",
        direction="asc",
        per_page=100,
        page=1,
    )
    items = []
    async with httpx.AsyncClient(headers=headers, timeout=8) as client:
        while True:
            response = await client.get(ISSUES, params=params)
            response.raise_for_status()
            page = response.json()
            if not isinstance(page, list):
                raise ValueError("Expected GitHub issue list")
            items.extend(page)
            if "next" not in response.links:
                break
            params["page"] += 1
    return standings(items)


class Leaderboard:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.snapshot = None
        self.refresh_at = 0
        self.stale = False

    async def get(self):
        async with self.lock:
            if monotonic() >= self.refresh_at:
                try:
                    rows = await asyncio.wait_for(fetch_standings(), timeout=30)
                except (
                    httpx.HTTPError,
                    TimeoutError,
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                ) as exc:
                    delay = 60
                    if isinstance(exc, httpx.HTTPStatusError):
                        headers = exc.response.headers
                        retry = headers.get("Retry-After", "")
                        reset = headers.get("X-RateLimit-Reset", "")
                        if retry.isdigit():
                            delay = max(delay, int(retry))
                        if (
                            reset.isdigit()
                            and headers.get("X-RateLimit-Remaining") == "0"
                        ):
                            delay = max(delay, int(reset) - time())
                    self.refresh_at = monotonic() + delay
                    self.stale = True
                else:
                    self.snapshot = {
                        "contributors": rows,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                    self.refresh_at = monotonic() + TTL
                    self.stale = False

            if self.snapshot is None:
                raise HTTPException(
                    503,
                    "Leaderboard temporarily unavailable",
                    headers={
                        "Retry-After": str(max(1, int(self.refresh_at - monotonic())))
                    },
                )
            return {**self.snapshot, "stale": self.stale}


board = Leaderboard()


@router.get("/contributors")
async def contributors():
    return await board.get()
