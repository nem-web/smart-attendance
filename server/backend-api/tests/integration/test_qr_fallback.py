"""Teacher-controlled QR fallback for technical face failures (Issue #640)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from bson import ObjectId

from app.api.routes import attendance
from app.services import attendance_device_service as devices
from app.services import attendance_socket_service as sockets
from app.services import qr_fallback, qr_service
from app.services.ml_client import MLClient, MLServiceError
from app.utils.jwt_token import create_jwt

pytestmark = pytest.mark.asyncio

FACE = {"embedding": [0.1], "location": {}, "is_live": True}


@pytest_asyncio.fixture
async def face_class(
    client, db, monkeypatch, login_teacher, student_token_header, mock_ml_client
):
    """A live face session with one enrolled student and a working ML service."""
    teacher, course, alice = ObjectId(), ObjectId(), ObjectId()
    headers = await login_teacher(teacher)
    await db.users.insert_one({"_id": alice, "role": "student", "name": "Alice"})
    await db.students.insert_one(
        {"userId": alice, "name": "Alice", "verified": True, "face_embeddings": [[0.1]]}
    )
    await db.subjects.insert_one(
        {
            "_id": course,
            "professor_ids": [teacher],
            "students": [{"student_id": alice, "verified": True}],
        }
    )
    monkeypatch.setattr(qr_service, "qr_attendance_col", db.qr_attendance)
    monkeypatch.setattr(sockets.sio, "enter_room", AsyncMock())
    monkeypatch.setattr(sockets.sio, "emit", AsyncMock())
    for sid, user, role in [
        ("teacher", teacher, "teacher"),
        ("student", alice, "student"),
        ("other", ObjectId(), "teacher"),
    ]:
        monkeypatch.setitem(
            sockets._socket_users, sid, {"user_id": str(user), "role": role}
        )
    monkeypatch.setattr(
        attendance,
        "parse_authentication_credential_json",
        lambda data: SimpleNamespace(id=data["id"]),
    )
    monkeypatch.setattr(devices, "is_registry_active", AsyncMock(return_value=True))
    monkeypatch.setattr(attendance, "verify_auth_response", AsyncMock())

    mock_ml_client.readiness_failure = AsyncMock(return_value=None)
    mock_ml_client.match_faces = AsyncMock(
        return_value={"success": True, "match": None}
    )

    room = {"sessionId": f"face-{ObjectId()}", "subjectId": str(course)}
    joined = await sockets.handle_join_session("teacher", {**room, "mode": "face"})
    control = {"sessionId": room["sessionId"], "generation": joined["generation"]}

    async def enable(enabled=True, sid="teacher", **changes):
        return await sockets.handle_set_qr_fallback(
            sid, {**control, "enabled": enabled, **changes}
        )

    async def open_fallback(reason=None, sid="teacher", **changes):
        return await sockets.handle_open_qr_fallback(
            sid, {**control, "reason": reason, **changes}
        )

    async def frame(faces=(), error=None):
        mock_ml_client.detect_faces = AsyncMock(
            return_value={"success": True, "faces": list(faces)}, side_effect=error
        )
        sockets._frame_last_processed.clear()
        await sockets.handle_process_frame(
            "teacher",
            {
                "token": create_jwt(str(teacher), "teacher"),
                "session_id": room["sessionId"],
                "subject_id": str(course),
                "image": "frame",
            },
        )

    async def generate():
        return await client.get(
            "/qr/generate",
            headers=headers,
            params={
                "course_id": str(course),
                "session_id": room["sessionId"],
                "generation": joined["generation"],
            },
        )

    async def scan(token):
        return await client.post(
            "/attendance/qr-mark",
            headers=student_token_header(str(alice)),
            json={
                "qr_token": token,
                "location": {"lat": 10, "lng": 76},
                "webauthn_credential": {"id": "proof"},
            },
        )

    yield SimpleNamespace(
        room=room,
        ml=mock_ml_client,
        enable=enable,
        open=open_fallback,
        frame=frame,
        generate=generate,
        scan=scan,
    )
    await sockets.stop_and_save_session(room["sessionId"])


@pytest.mark.parametrize(
    "reason", [qr_fallback.ML_TIMEOUT, qr_fallback.ML_UNAVAILABLE, qr_fallback.ML_ERROR]
)
async def test_ml_failure_opens_fallback_and_records_reason(face_class, db, reason):
    c = face_class
    assert (await c.enable())["ok"]
    await c.frame(error=MLServiceError("failed", reason))
    assert sockets.sio.emit.await_args_list[-2].args[1]["reason"] == reason

    opened = await c.open()
    assert opened["ok"] and opened["reason"] == reason
    assert opened["source"] == "server"

    response = await c.scan((await c.generate()).json()["qr_token"])
    assert response.status_code == 200, response.text
    assert response.json()["method"] == "qr_fallback"
    assert response.json()["fallback_reason"] == reason
    # An outage says nothing about whether the student is really there.
    assert response.json()["proxy_suspected"] is False

    mark = await db.attendance.find_one({})
    assert mark["present"] and mark["method"] == "qr_fallback"
    saved = await db.qr_attendance.find_one({})
    assert saved["method"] == "qr_fallback" and saved["fallback"]["reason"] == reason
    log = await db.attendance_logs.find_one({})
    assert log["students"][0]["fallbackReason"] == reason


async def test_no_codes_until_enabled_and_opened(face_class):
    c = face_class
    await c.frame(error=MLServiceError("failed"))
    assert (await c.generate()).status_code == 403
    assert not (await c.open())["ok"]
    await c.enable()
    # Allowing the fallback does not open it.
    assert (await c.generate()).status_code == 403
    assert (await c.open())["ok"]
    assert (await c.generate()).status_code == 200


async def test_disabling_rejects_a_code_already_on_screen(face_class, db):
    c = face_class
    await c.enable()
    await c.open("camera_unavailable")
    token = (await c.generate()).json()["qr_token"]
    await c.enable(False)
    assert (await c.scan(token)).status_code == 403
    assert (await c.generate()).status_code == 403
    assert await db.attendance.count_documents({}) == 0
    # Enabling again must not bring the old decision back.
    await c.enable()
    assert (await c.scan(token)).status_code == 403


@pytest.mark.parametrize("face", [{**FACE, "is_live": False}, FACE])
@pytest.mark.parametrize("reported", [None, "camera_unavailable", "ml_timeout"])
async def test_mismatch_or_failed_liveness_never_opens_fallback(
    face_class, face, reported
):
    c = face_class
    await c.enable()
    await c.frame(faces=[face])
    refused = await c.open(reported)
    assert not refused["ok"] and "working" in refused["message"]
    assert (await c.generate()).status_code == 403


async def test_identity_results_survive_a_later_outage(face_class, db):
    c = face_class
    await c.enable()
    await c.frame(faces=[{**FACE, "is_live": False}, FACE])
    await c.frame(error=MLServiceError("down", qr_fallback.ML_UNAVAILABLE))
    await c.open()
    await c.scan((await c.generate()).json()["qr_token"])
    assert (await db.qr_attendance.find_one({}))["fallback"] == {
        "reason": "ml_unavailable",
        "source": "server",
        "session_liveness_failures": 1,
        "session_unmatched_faces": 1,
    }


async def test_results_from_before_the_policy_are_counted(face_class, db):
    c = face_class
    await c.frame(faces=[{**FACE, "is_live": False}, FACE])
    await c.enable()
    await c.frame(error=MLServiceError("down"))
    await c.open()
    await c.scan((await c.generate()).json()["qr_token"])
    saved = (await db.qr_attendance.find_one({}))["fallback"]
    assert saved["session_liveness_failures"] == saved["session_unmatched_faces"] == 1


@pytest.mark.parametrize("used", [False, "policy", "results"])
async def test_disconnect_drops_only_an_unused_face_room(face_class, used):
    c = face_class
    if used == "policy":
        await c.enable()
    elif used == "results":
        await c.frame(faces=[FACE])
    await sockets.disconnect("another-connection")
    assert c.room["sessionId"] in sockets.session_locations
    await sockets.disconnect("teacher")
    assert (c.room["sessionId"] in sockets.session_locations) is bool(used)


async def test_a_processed_frame_ends_the_failure(face_class):
    c = face_class
    await c.enable()
    await c.frame(error=MLServiceError("failed"))
    await c.frame()
    assert not (await c.open())["ok"]


async def test_server_checks_a_claimed_ml_failure(face_class):
    c = face_class
    await c.enable()
    assert not (await c.open("ml_unavailable"))["ok"]
    c.ml.readiness_failure.return_value = qr_fallback.ML_UNAVAILABLE
    opened = await c.open("ml_timeout")
    assert opened["ok"] and opened["reason"] == "ml_unavailable"


@pytest.mark.parametrize("reason", ["camera_unavailable", "network_interruption"])
async def test_teacher_device_failure_is_labelled_as_reported(face_class, reason):
    await face_class.enable()
    opened = await face_class.open(reason)
    assert opened["ok"] and opened["reason"] == reason
    assert opened["source"] == "teacher"


async def test_non_ml_errors_are_not_technical_face_failures(face_class, monkeypatch):
    c = face_class
    await c.enable()
    monkeypatch.setattr(
        sockets.db, "students", SimpleNamespace(find=lambda *_: 1 / 0), raising=False
    )
    await c.frame(faces=[FACE])
    errors = [
        call.args[1]
        for call in sockets.sio.emit.await_args_list
        if call.args[0] == "ml_error"
    ]
    assert len(errors) == 1 and "reason" not in errors[0]
    assert not (await c.open())["ok"]


@pytest.mark.parametrize("sid", ["student", "other", "unknown"])
async def test_only_the_session_teacher_controls_the_policy(face_class, sid):
    c = face_class
    assert not (await c.enable(sid=sid))["ok"]
    await c.enable()
    assert not (await c.open("camera_unavailable", sid=sid))["ok"]
    assert not (await c.enable(False, sid=sid))["ok"]
    assert (await c.open("camera_unavailable"))["ok"]


async def test_malformed_and_stale_requests_are_rejected(face_class):
    c = face_class
    assert not (await c.enable("yes"))["ok"]
    assert not (await c.enable(generation="old"))["ok"]
    assert not (await c.enable(sessionId=None))["ok"]
    await c.enable()
    for reason in ["liveness_failed", ["camera_unavailable"], {"a": 1}, 7]:
        assert not (await c.open(reason))["ok"]


async def test_rejoin_keeps_policy_but_cannot_change_mode(face_class):
    c = face_class
    await c.enable()
    await c.open("camera_unavailable")
    # A second connection of the same teacher shows the code.
    assert (await sockets.handle_join_session("teacher", c.room))["ok"]
    assert (await c.generate()).status_code == 200
    result = await sockets.handle_join_session("teacher", {**c.room, "mode": "qr"})
    assert not result["ok"]
    await c.enable(False)
    await sockets.handle_join_session("teacher", {**c.room, "mode": "face"})
    assert (await c.generate()).status_code == 403


async def test_standalone_qr_ignores_the_policy_and_the_ml_service(face_class, db):
    c = face_class
    c.ml.detect_faces = AsyncMock(side_effect=AssertionError("ML must not be used"))
    c.room["sessionId"] = str(ObjectId())
    joined = await sockets.handle_join_session("teacher", c.room)
    token = await qr_service.generate_qr_for_course(
        c.room["subjectId"],
        sockets._socket_users["teacher"]["user_id"],
        c.room["sessionId"],
        joined["generation"],
    )
    response = await c.scan(token["qr_token"])
    assert response.status_code == 200, response.text
    assert response.json()["method"] == "qr"
    assert response.json()["fallback_reason"] is None
    assert (await db.attendance.find_one({}))["method"] == "signed_qr"
    assert "fallback" not in await db.qr_attendance.find_one({})
    # The policy events do not apply to a standalone room.
    control = {**c.room, "generation": joined["generation"], "enabled": True}
    assert not (await sockets.handle_set_qr_fallback("teacher", control))["ok"]


def _ml_client(handler):
    ml = MLClient()
    ml.api_key, ml.max_retries = "key", 1
    ml.client = httpx.AsyncClient(
        base_url="http://ml", transport=httpx.MockTransport(handler)
    )
    return ml


def _fail(error):
    def handler(request):
        raise error("failed", request=request)

    return handler


@pytest.mark.parametrize(
    "handler, reason, readiness",
    [
        (_fail(httpx.ReadTimeout), "ml_timeout", "ml_timeout"),
        (_fail(httpx.ConnectError), "ml_unavailable", "ml_unavailable"),
        (lambda _: httpx.Response(503), "ml_unavailable", "ml_unavailable"),
        (lambda _: httpx.Response(500), "ml_error", "ml_unavailable"),
        (lambda _: httpx.Response(200, text="not json"), "ml_error", None),
    ],
)
async def test_ml_client_classifies_failures(handler, reason, readiness):
    ml = _ml_client(handler)
    with pytest.raises(MLServiceError) as failure:
        await ml.detect_faces("image")
    assert failure.value.reason == reason
    assert await ml.readiness_failure() == readiness
    await ml.close()


async def test_missing_ml_key_is_an_outage():
    ml = _ml_client(lambda _: httpx.Response(200))
    ml.api_key = None
    with pytest.raises(MLServiceError) as failure:
        await ml.detect_faces("image")
    assert failure.value.reason == "ml_unavailable"
    assert await ml.readiness_failure() == "ml_unavailable"
    await ml.close()
