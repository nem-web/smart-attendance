"""Signed QR contract across the live room, HTTP routes and MongoDB ledger."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import jwt
import pytest
import pytest_asyncio
from bson import ObjectId

from app.api.routes import attendance
from app.services import attendance_device_service as devices
from app.services import attendance_socket_service as sockets
from app.services import qr_service
from app.utils import qr_token
from app.utils.school_time import school_today

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def classroom(client, db, monkeypatch, login_teacher, student_token_header):
    teacher, course, alice, bob, outsider = (ObjectId() for _ in range(5))
    headers = await login_teacher(teacher)
    for student in [alice, bob, outsider]:
        await db.users.insert_one({"_id": student, "role": "student"})
    await db.subjects.insert_one(
        {
            "_id": course,
            "professor_ids": [teacher],
            "students": [{"student_id": uid} for uid in [alice, bob]],
        }
    )
    monkeypatch.setattr(qr_service, "qr_attendance_col", db.qr_attendance)
    monkeypatch.setattr(sockets.sio, "enter_room", AsyncMock())
    monkeypatch.setattr(sockets.sio, "emit", AsyncMock())
    monkeypatch.setitem(
        sockets._socket_users,
        "teacher",
        {
            "user_id": str(teacher),
            "role": "teacher",
        },
    )
    room = {"sessionId": str(ObjectId()), "subjectId": str(course)}
    ack = await sockets.handle_join_session("teacher", room)
    params = {
        "course_id": str(course),
        "session_id": room["sessionId"],
        "generation": ack["generation"],
    }
    response = await client.get("/qr/generate", headers=headers, params=params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert 0 < response.json()["expires_in_seconds"] <= qr_token.QR_TOKEN_TTL_SECONDS
    token = response.json()["qr_token"]
    assert qr_token.decode_qr_token(token)["teacher_id"] == str(teacher)

    # Simulate the physical authenticator only. Keep HTTP auth and Mongo writes.
    monkeypatch.setattr(
        attendance,
        "parse_authentication_credential_json",
        lambda data: SimpleNamespace(id=data["id"]),
    )
    monkeypatch.setattr(devices, "is_registry_active", AsyncMock(return_value=True))
    monkeypatch.setattr(attendance, "verify_auth_response", AsyncMock())

    async def scan(user=alice, **changes):
        return await client.post(
            "/attendance/qr-mark",
            headers=student_token_header(str(user)),
            json={
                "qr_token": token,
                "location": {"lat": 10, "lng": 76},
                "webauthn_credential": {"id": "proof"},
                **changes,
            },
        )

    yield SimpleNamespace(
        scan=scan,
        alice=alice,
        bob=bob,
        outsider=outsider,
        params=params,
        token=token,
        headers=headers,
        room=room,
    )
    await sockets.stop_and_save_session(room["sessionId"])


async def test_shared_class_code_and_concurrent_replay(classroom, db):
    c = classroom
    results = await asyncio.gather(c.scan(), c.scan())
    assert sorted(r.status_code for r in results) == [200, 409]
    assert (await c.scan(c.bob)).status_code == 200
    assert (await c.scan()).status_code == 409
    assert await db.attendance.count_documents({}) == 2
    assert await db.qr_attendance.count_documents({}) == 2
    assert await db.qr_nonces.count_documents({}) == 2
    events = [
        call
        for call in sockets.sio.emit.await_args_list
        if call.args[0] == "student_scanned"
    ]
    assert len(events) == 2
    assert all(call.kwargs["room"] == c.room["sessionId"] for call in events)


async def test_rejects_forgery_expiry_and_unsigned_legacy_payload(
    classroom, client, db, student_token_header
):
    c = classroom
    head, body, signature = c.token.split(".")
    altered = ("A" if signature[0] != "A" else "B") + signature[1:]
    assert (await c.scan(qr_token=f"{head}.{body}.{altered}")).status_code == 400
    claims = qr_token.decode_qr_token(c.token)
    claims["exp"] = int(time.time()) - 1
    expired = jwt.encode(
        claims, qr_token.QR_JWT_SECRET, algorithm=qr_token.QR_JWT_ALGORITHM
    )
    response = await c.scan(qr_token=expired)
    assert response.status_code == 400 and "expired" in response.json()["detail"]
    legacy = {
        **c.room,
        "date": school_today().isoformat(),
        "latitude": 10,
        "longitude": 76,
        "webauthn_credential": {"id": "proof"},
    }
    for changes, status in [
        ({"token": "unsigned"}, 400),
        ({"token": c.token, "sessionId": "another"}, 403),
    ]:
        result = await client.post(
            "/attendance/mark-qr",
            json={**legacy, **changes},
            headers=student_token_header(str(c.alice)),
        )
        assert result.status_code == status
    assert await db.attendance.count_documents({}) == 0


async def test_identity_enrollment_and_device_checks_precede_nonce(classroom, db):
    c = classroom
    assert (await c.scan(student_id=str(c.bob))).status_code == 403
    assert (await c.scan(c.outsider)).status_code == 400
    devices.is_registry_active.return_value = False
    assert (await c.scan()).status_code == 403
    assert await db.qr_nonces.count_documents({}) == 0
    assert await db.attendance.count_documents({}) == 0


async def test_closed_or_reused_room_and_wrong_owner(
    classroom, client, db, login_teacher
):
    c = classroom
    other = await login_teacher(ObjectId())
    assert (
        await client.get("/qr/generate", params=c.params, headers=other)
    ).status_code == 403
    assert (await client.get("/qr/generate", params=c.params)).status_code == 401
    await sockets.stop_and_save_session(c.room["sessionId"])
    assert (await c.scan()).status_code == 403
    joined = await sockets.handle_join_session("teacher", c.room)
    assert joined["generation"] != c.params["generation"]
    assert (await c.scan()).status_code == 403
    assert await db.attendance.count_documents({}) == 0


async def test_revoked_course_owner_cannot_authorize_scans(classroom, db):
    await db.subjects.update_one({}, {"$set": {"professor_ids": []}})
    assert (await classroom.scan()).status_code == 403
    assert await db.attendance.count_documents({}) == 0


async def test_disconnected_teacher_pauses_issuance_and_scans(classroom, client, db):
    await sockets.disconnect("teacher")
    result = await client.get(
        "/qr/generate", params=classroom.params, headers=classroom.headers
    )
    assert result.status_code == 403
    assert (await classroom.scan()).status_code == 403
    assert await db.attendance.count_documents({}) == 0


async def test_slow_notification_does_not_lock_or_follow_reused_room(
    classroom, db, client, monkeypatch
):
    lookup_started = asyncio.Event()
    resume = asyncio.Event()

    async def slow_lookup(*args, **kwargs):
        lookup_started.set()
        await resume.wait()
        return {"name": "Alice"}

    monkeypatch.setattr(db, "students", SimpleNamespace(find_one=slow_lookup))
    pending = asyncio.create_task(classroom.scan())
    try:
        await asyncio.wait_for(lookup_started.wait(), timeout=5)
        assert await db.attendance.count_documents({}) == 1
        refresh = await asyncio.wait_for(
            client.get(
                "/qr/generate", params=classroom.params, headers=classroom.headers
            ),
            timeout=3,
        )
        assert refresh.status_code == 200
        closed = await asyncio.wait_for(
            sockets.stop_and_save_session(classroom.room["sessionId"]), timeout=3
        )
        assert closed["ok"]
        joined = await sockets.handle_join_session("teacher", classroom.room)
        assert joined["generation"] != classroom.params["generation"]
    finally:
        resume.set()
        response = await pending
    assert response.status_code == 200
    assert not any(
        call.args[0] == "student_scanned" for call in sockets.sio.emit.await_args_list
    )


async def test_notification_failure_does_not_undo_committed_scan(classroom, db):
    sockets.sio.emit.side_effect = RuntimeError("socket unavailable")
    assert (await classroom.scan()).status_code == 200
    assert (await classroom.scan()).status_code == 409
    assert await db.attendance.count_documents({}) == 1


async def test_slow_socket_delivery_does_not_block_another_scan(classroom, db):
    sending = asyncio.Event()
    resume = asyncio.Event()

    async def delay_first(event, data, **kwargs):
        if event == "student_scanned" and data["student"]["id"] == str(classroom.alice):
            sending.set()
            await resume.wait()

    sockets.sio.emit.side_effect = delay_first
    first = asyncio.create_task(classroom.scan())
    try:
        await asyncio.wait_for(sending.wait(), timeout=5)
        second = await asyncio.wait_for(classroom.scan(classroom.bob), timeout=3)
        assert second.status_code == 200
    finally:
        resume.set()
        response = await first
    assert response.status_code == 200
    assert await db.attendance.count_documents({}) == 2
