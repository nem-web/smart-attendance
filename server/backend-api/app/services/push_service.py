"""
Web Push subscriptions and delivery.

Endpoints and keys let anyone holding them push to a browser, so they are
never written to logs.
"""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import List

from bson import ObjectId
from pywebpush import WebPushException, webpush
from urllib3.util import parse_url

from ..core.config import VAPID_PRIVATE_KEY, VAPID_PUBLIC_KEY, VAPID_SUBJECT
from ..db.mongo import db

logger = logging.getLogger(__name__)

# Push runs in progress. asyncio itself keeps only weak references to tasks.
running_tasks: set = set()

# The server posts to whatever endpoint it stores, so only the browser vendors'
# push services are accepted.
PUSH_HOSTS = ("fcm.googleapis.com",)
PUSH_HOST_SUFFIXES = (
    ".push.services.mozilla.com",
    ".push.apple.com",
    ".notify.windows.com",
)
PUSH_TIMEOUT_SECONDS = 10
# How long the push service keeps a message for an offline device
PUSH_TTL_SECONDS = 24 * 60 * 60
MAX_SUBSCRIPTIONS_PER_USER = 5
# How many sends run at the same time
PUSH_BATCH_SIZE = 20

# Fixed texts: no names, subjects or attendance data leave the server
MESSAGES = {
    "assignment": {
        "title": "Assignment reminder",
        "body": "Open Smart Attendance to see the details.",
    },
    "exam": {
        "title": "Exam alert",
        "body": "Open Smart Attendance to see the details.",
    },
}


def is_configured() -> bool:
    return bool(VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and VAPID_SUBJECT)


def is_allowed_endpoint(endpoint: str) -> bool:
    if "\\" in endpoint or any(char.isspace() for char in endpoint):
        return False
    try:
        # The same parser requests uses, so the checked host is the called host
        url = parse_url(endpoint)
    except ValueError:
        return False
    host = url.host or ""
    return (
        url.scheme == "https"
        and url.auth is None
        and url.port in (None, 443)
        and (host in PUSH_HOSTS or host.endswith(PUSH_HOST_SUFFIXES))
    )


async def save_subscription(user_id: str, endpoint: str, keys: dict) -> None:
    # An endpoint identifies one browser, which belongs to whoever opted in last
    owner = ObjectId(user_id)
    await db.push_subscriptions.update_one(
        {"endpoint": endpoint},
        {
            "$set": {
                "user_id": owner,
                "keys": keys,
                "updated_at": datetime.now(timezone.utc),
            }
        },
        upsert=True,
    )

    # Drop the oldest ones over the cap. Trimming after the write also holds
    # when two browsers subscribe at once.
    extra = (
        await db.push_subscriptions.find({"user_id": owner}, {"_id": 1})
        .sort([("updated_at", -1), ("_id", -1)])
        .skip(MAX_SUBSCRIPTIONS_PER_USER)
        .to_list(None)
    )
    if extra:
        await db.push_subscriptions.delete_many(
            {"_id": {"$in": [s["_id"] for s in extra]}}
        )


async def delete_subscription(user_id: str, endpoint: str) -> int:
    result = await db.push_subscriptions.delete_one(
        {"endpoint": endpoint, "user_id": ObjectId(user_id)}
    )
    return result.deleted_count


def _send(subscription: dict, data: str) -> None:
    webpush(
        subscription_info={
            "endpoint": subscription["endpoint"],
            "keys": subscription["keys"],
        },
        data=data,
        vapid_private_key=VAPID_PRIVATE_KEY,
        # A new dict each time: pywebpush adds the audience to it
        vapid_claims={"sub": VAPID_SUBJECT},
        timeout=PUSH_TIMEOUT_SECONDS,
        ttl=PUSH_TTL_SECONDS,
    )


async def _deliver(subscription: dict, data: str) -> None:
    try:
        await asyncio.to_thread(_send, subscription, data)
    except WebPushException as error:
        # An error response is falsy, so compare with None
        response = error.response
        status = None if response is None else response.status_code
        if status in (404, 410):
            await db.push_subscriptions.delete_one({"_id": subscription["_id"]})
        else:
            logger.warning("Push delivery failed: status=%s", status)
    except Exception as error:
        # The message can hold the endpoint, so only the type is logged
        logger.warning("Push delivery failed: %s", type(error).__name__)


def dispatch(emails: List[str], kind: str) -> None:
    """Start a push run now, so it does not wait for the emails."""
    task = asyncio.create_task(notify_students(emails, kind))
    running_tasks.add(task)
    task.add_done_callback(running_tasks.discard)


async def notify_students(emails: List[str], kind: str) -> None:
    """Push a reminder to every subscribed browser of these students."""
    if not is_configured():
        return

    try:
        students = await db.students.find(
            {"email": {"$in": list(emails)}}, {"userId": 1}
        ).to_list(None)
        user_ids = [s["userId"] for s in students if s.get("userId")]
        cursor = db.push_subscriptions.find({"user_id": {"$in": user_ids}})

        data = json.dumps(MESSAGES[kind])
        while batch := await cursor.to_list(PUSH_BATCH_SIZE):
            await asyncio.gather(*(_deliver(s, data) for s in batch))
    except Exception as error:
        logger.warning("Push notification run failed: %s", type(error).__name__)
