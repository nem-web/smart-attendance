import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from bson import ObjectId
from pywebpush import WebPushException

from app.services import push_service
from app.utils.jwt_token import create_access_token, hash_session_id

ENDPOINT = "https://fcm.googleapis.com/fcm/send/browser-1"
SUBSCRIPTION = {"endpoint": ENDPOINT, "keys": {"p256dh": "key", "auth": "secret"}}
URL = "/notifications/push/subscription"


@pytest.fixture(autouse=True)
def vapid():
    with (
        patch.object(push_service, "VAPID_PUBLIC_KEY", "public"),
        patch.object(push_service, "VAPID_PRIVATE_KEY", "private"),
        patch.object(push_service, "VAPID_SUBJECT", "mailto:admin@example.com"),
    ):
        yield


@pytest_asyncio.fixture
async def student(db, student_token_header):
    user_id = ObjectId()
    await db.users.insert_one({"_id": user_id, "role": "student"})
    await db.students.insert_one(
        {"userId": user_id, "name": "Asha", "email": "asha@example.com"}
    )
    return user_id, student_token_header(str(user_id))


async def send_assignment(client, header):
    response = await client.post(
        "/notifications/assignment",
        headers=header,
        json={
            "student_emails": ["asha@example.com"],
            "assignment_title": "Essay",
            "subject": "History",
            "due_date": "2027-01-10",
            "teacher_name": "Mr Rao",
        },
    )
    assert response.status_code == 200
    await asyncio.gather(*push_service.running_tasks)


@pytest.mark.asyncio
async def test_push_routes_need_login(client):
    public_key = await client.get("/notifications/push/public-key")
    subscribe = await client.post(URL, json=SUBSCRIPTION)
    unsubscribe = await client.request("DELETE", URL, json={"endpoint": ENDPOINT})

    assert public_key.status_code == 401
    assert subscribe.status_code == 401
    assert unsubscribe.status_code == 401


@pytest.mark.asyncio
async def test_public_key_only_when_configured(client, student):
    _, header = student
    response = await client.get("/notifications/push/public-key", headers=header)
    assert response.json() == {"public_key": "public"}

    with patch.object(push_service, "VAPID_PRIVATE_KEY", None):
        response = await client.get("/notifications/push/public-key", headers=header)
    assert response.status_code == 503


@pytest.mark.asyncio
async def test_only_the_owner_can_remove_a_subscription(
    client, db, student, student_token_header
):
    user_id, header = student
    other = student_token_header(str(ObjectId()))
    response = await client.post(URL, headers=header, json=SUBSCRIPTION)
    assert response.status_code == 201

    response = await client.request(
        "DELETE", URL, headers=other, json={"endpoint": ENDPOINT}
    )
    assert response.json() == {"removed": 0}
    saved = await db.push_subscriptions.find_one({"endpoint": ENDPOINT})
    assert saved["user_id"] == user_id

    response = await client.request(
        "DELETE", URL, headers=header, json={"endpoint": ENDPOINT}
    )
    assert response.json() == {"removed": 1}
    assert await db.push_subscriptions.count_documents({}) == 0


@pytest.mark.asyncio
async def test_oldest_subscription_is_dropped_over_the_cap(client, db, student):
    _, header = student
    cap = push_service.MAX_SUBSCRIPTIONS_PER_USER
    endpoints = [f"{ENDPOINT}-{number}" for number in range(cap + 1)]
    for endpoint in endpoints:
        response = await client.post(
            URL, headers=header, json={**SUBSCRIPTION, "endpoint": endpoint}
        )
        assert response.status_code == 201
        # Mongo stores milliseconds, so keep the order unambiguous
        await asyncio.sleep(0.002)

    saved = await db.push_subscriptions.distinct("endpoint")
    assert sorted(saved) == sorted(endpoints[1:])


@pytest.mark.asyncio
async def test_delivery_runs_in_bounded_batches(db, student):
    user_id, _ = student
    total = push_service.PUSH_BATCH_SIZE + 1
    await db.push_subscriptions.insert_many(
        [
            {**SUBSCRIPTION, "endpoint": f"{ENDPOINT}-{number}", "user_id": user_id}
            for number in range(total)
        ]
    )
    running, peak, sent = 0, 0, 0

    async def deliver(subscription, data):
        nonlocal running, peak, sent
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        sent += 1

    with patch.object(push_service, "_deliver", deliver):
        await push_service.notify_students(["asha@example.com"], "exam")

    assert sent == total
    assert peak == push_service.PUSH_BATCH_SIZE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/fcm/send/x",
        "https://localhost/push",
        "https://fcm.googleapis.com.evil.example/x",
        "https://user@fcm.googleapis.com/x",
        "https://fcm.googleapis.com:8443/x",
        "https://evil.example\\@fcm.googleapis.com/x",
    ],
)
async def test_unsupported_endpoint_is_rejected(client, db, student, endpoint):
    _, header = student
    response = await client.post(
        URL, headers=header, json={**SUBSCRIPTION, "endpoint": endpoint}
    )

    assert response.status_code == 400
    assert await db.push_subscriptions.count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("session,remaining", [("new", 0), ("old", 1), (None, 1)])
async def test_only_the_current_session_logout_removes_subscriptions(
    client, db, student, session, remaining
):
    user_id, header = student
    await client.post(URL, headers=header, json=SUBSCRIPTION)
    await db.users.update_one(
        {"_id": user_id},
        {"$set": {"current_active_session": hash_session_id("new")}},
    )

    token = create_access_token(str(user_id), "student", session_id=session)
    response = await client.post(
        "/auth/logout", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    assert await db.push_subscriptions.count_documents({}) == remaining


@pytest.mark.asyncio
async def test_reminder_pushes_without_personal_data(
    client, student, teacher_token_header
):
    _, header = student
    await client.post(URL, headers=header, json=SUBSCRIPTION)

    with patch.object(push_service, "webpush") as webpush:
        await send_assignment(client, teacher_token_header(str(ObjectId())))

    sent = webpush.call_args.kwargs
    assert sent["subscription_info"] == SUBSCRIPTION
    assert sent["timeout"] == push_service.PUSH_TIMEOUT_SECONDS
    assert json.loads(sent["data"]) == push_service.MESSAGES["assignment"]


@pytest.mark.asyncio
async def test_push_does_not_wait_for_email(
    client, student, teacher_token_header, mock_all_emails
):
    _, header = student
    await client.post(URL, headers=header, json=SUBSCRIPTION)
    loop = asyncio.get_running_loop()
    pushed = asyncio.Event()
    emailed = []

    async def slow_email(*args, **kwargs):
        # Finishes only if the push went out while this email was pending
        await asyncio.wait_for(pushed.wait(), timeout=5)
        emailed.append(True)

    mock_all_emails.side_effect = slow_email
    with patch.object(
        push_service,
        "webpush",
        side_effect=lambda **kwargs: loop.call_soon_threadsafe(pushed.set),
    ):
        await send_assignment(client, teacher_token_header(str(ObjectId())))

    assert emailed == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("status,remaining", [(404, 0), (410, 0), (500, 1)])
async def test_failed_delivery(
    client, db, student, teacher_token_header, status, remaining
):
    _, header = student
    await client.post(URL, headers=header, json=SUBSCRIPTION)
    error = WebPushException(ENDPOINT, response=MagicMock(status_code=status))

    with (
        patch.object(push_service, "webpush", side_effect=error),
        patch.object(push_service, "logger") as logger,
    ):
        await send_assignment(client, teacher_token_header(str(ObjectId())))

    assert await db.push_subscriptions.count_documents({}) == remaining
    assert logger.warning.called == bool(remaining)
    assert ENDPOINT not in str(logger.warning.call_args_list)
