import sys
import os
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from datetime import datetime, timedelta, timezone
from httpx import AsyncClient, ASGITransport
from motor.motor_asyncio import AsyncIOMotorClient

# Set environment variable BEFORE any app import
os.environ["MONGO_DB_NAME"] = "test_smart_attendance"

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


# @pytest.fixture(scope="session")
# def event_loop():
#     """Provide a fresh event loop per test session (avoids closed-loop errors)."""
#     loop = asyncio.new_event_loop()
#     yield loop
#     loop.close()


@pytest_asyncio.fixture(scope="function")
async def db_client():
    """Get the MongoDB client for tests"""
    mongo_uri = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=2000)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB not available - skipping integration tests")

    yield client

    # Close client after test
    client.close()


@pytest_asyncio.fixture(scope="function")
async def db(db_client):
    """
    Returns a clean database for each test.
    """
    db_name = os.environ["MONGO_DB_NAME"]
    # Drop database to ensure clean state
    try:
        await db_client.drop_database(db_name)
    except Exception:
        pass

    database = db_client[db_name]

    # Patch the global db instance to use the test client's database
    # This ensures it uses the correct event loop for each test function
    # Also patch modules that have already imported db
    patchers = [
        patch("app.db.mongo.db", database),
        patch("app.db.mongo.client", db_client),
    ]

    # Try patching other modules if they are already imported
    modules_to_patch = [
        "app.api.routes.analytics.db",
        "app.api.routes.attendance.db",
        "app.api.routes.auth.db",
        "app.api.routes.students.db",
        "app.api.routes.teacher_settings.db",
        "app.api.routes.schedule.db",  # Added
        "app.api.deps.db",
        "app.services.attendance.db",
        "app.services.attendance_daily.db",
        "app.services.qr_service.db",
        "app.services.attendance_alerts.db",
        "app.services.students.db",
        "app.services.subject_service.db",
        "app.services.schedule_service.db",  # Added
        "app.db.subjects_repo.db",
        "app.services.notification_service.db",
        "app.services.webauthn_service.db",
        "app.services.attendance_socket_service.db",
        "app.api.routes.webauthn.db",
        "app.api.routes.reports.db",
        "app.api.routes.notifications.db",
        "app.services.push_service.db",
    ]

    started_patchers = []

    for p in patchers:
        p.start()
        started_patchers.append(p)

    for target in modules_to_patch:
        try:
            # Check if module is loaded (simple heuristic using sys.modules)
            module_name = target.rsplit(".", 1)[0]
            if module_name in sys.modules:
                p = patch(target, database)
                p.start()
                started_patchers.append(p)
        except Exception:
            pass

    yield database

    # Stop patches
    for p in reversed(started_patchers):
        p.stop()

    # Cleanup after test
    try:
        await db_client.drop_database(db_name)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def mock_all_emails():
    """Globally mock BrevoEmailService to prevent network calls/errors during tests."""
    with patch(
        "app.core.email.BrevoEmailService._send_email", new_callable=AsyncMock
    ) as mock:
        yield mock


@pytest.fixture(autouse=True)
def disable_limiter_by_default():
    """
    Disable rate limiting by default for all tests to prevent 429 errors
    and ensuring consistent test environment.
    Individual tests like test_rate_limiting.py can override this.
    """
    from app.core.limiter import limiter
    # original_state = limiter.enabled # Assuming it might be True initially

    # Disable by default
    limiter.enabled = False

    yield

    # Restore original state (important if other tests expect a specific default)
    # But for tests, we generally want it disabled unless specified
    # limiter.enabled = original_state # Don't restore blindly if we want default OFF


@pytest_asyncio.fixture(scope="function")
async def client(db):
    """
    Async client for API requests.
    """
    from app.main import create_app
    from app.core.limiter import limiter

    app = create_app()

    # Disable rate limiting for tests (redundant with autouse but safe)
    limiter.enabled = False

    # Ensure app uses the correct DB.
    # app.db.mongo.db should point to 'test_smart_attendance' because of env var.

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api"
    ) as ac:
        yield ac

    # Re-enable rate limiting after test
    # NO! Don't re-enable here because the autouse fixture manages the "default off" state.
    # If we re-enable here, we break other tests that run after this and don't use the client fixture but use the global limiter.
    # So remove re-enable here.
    # limiter.enabled = True


@pytest.fixture(autouse=True)
def mock_ml_client():
    """Mock ML client to avoid closing the event loop during tests."""
    with patch("app.services.ml_client.ml_client") as mock:
        mock.close = AsyncMock()
        mock.detect_faces = AsyncMock(return_value={"success": True, "faces": []})
        mock.get_embeddings = AsyncMock(
            return_value={"success": True, "embeddings": []}
        )
        yield mock


@pytest.fixture
def test_user_data():
    return {
        "email": "test@example.com",
        "name": "Test Teacher",
        "password": "password123",
        "role": "teacher",
        "college_name": "Test College",
        "employee_id": "EMP001",
        "phone": "1234567890",
        "branch": "CSE",
    }


@pytest_asyncio.fixture(scope="function")
async def auth_token(client, db, test_user_data):
    """
    Registers and logs in a test user, returning a valid JWT token.
    """
    # Mock email service
    from unittest.mock import patch

    # Register
    with patch("app.core.email.BrevoEmailService.send_verification_email"):
        await client.post("/auth/register", json=test_user_data)

    # Verify manually
    await db.users.update_one(
        {"email": test_user_data["email"]}, {"$set": {"is_verified": True}}
    )

    # Login
    login_data = {
        "email": test_user_data["email"],
        "password": test_user_data["password"],
    }

    response = await client.post("/auth/login", json=login_data)

    print("STATUS:", response.status_code)
    print("BODY:", response.json())

    return response.json()["token"]


@pytest.fixture
def make_token_header():
    """
    Factory fixture to create JWT token headers for any role, with exp claim.
    """
    from jose import jwt
    from app.core.config import settings

    def _create_header(user_id: str, role: str, email: str = None):
        email = email or f"{role}@test.com"
        exp = datetime.now(timezone.utc) + timedelta(days=30)
        token_payload = {
            "sub": user_id,
            "role": role,
            "email": email,
            "exp": int(exp.timestamp()),
        }
        token = jwt.encode(
            token_payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM
        )
        return {"Authorization": f"Bearer {token}"}

    return _create_header


@pytest.fixture
def teacher_token_header(make_token_header):
    return lambda tid: make_token_header(tid, "teacher")


@pytest_asyncio.fixture
async def login_teacher(db):
    """Create a teacher with the given ID and return their auth headers."""
    from app.utils.jwt_token import create_jwt

    async def _login(teacher_id):
        await db.users.insert_one({"_id": teacher_id, "role": "teacher"})
        await db.teachers.insert_one({"userId": teacher_id})
        return {"Authorization": f"Bearer {create_jwt(str(teacher_id), 'teacher')}"}

    return _login


@pytest.fixture
def student_token_header(make_token_header):
    return lambda sid: make_token_header(sid, "student")


@pytest.fixture
def live_qr(monkeypatch):
    """Issue a QR for a known active room, with no state shared between tests."""
    from bson import ObjectId
    from app.services import attendance_socket_service as sessions
    from app.utils.qr_token import create_qr_token

    teacher = ObjectId()
    monkeypatch.setattr(sessions, "_session_save_locks", {})

    def issue(course_id, room="class", owner=teacher):
        monkeypatch.setitem(
            sessions._socket_users, "teacher-sid", {"user_id": str(owner)}
        )
        monkeypatch.setitem(
            sessions.session_locations,
            room,
            {
                "subjectId": str(ObjectId(course_id)),
                "teacher_id": str(owner),
                "teacher_sid": "teacher-sid",
                "lat": 0,
                "lon": 0,
            },
        )
        monkeypatch.setitem(sessions.active_sessions, room, [])
        monkeypatch.setitem(sessions._session_generations, room, "test:1")
        return create_qr_token(str(course_id), str(owner), room, "test:1")

    issue.teacher = teacher
    return issue


@pytest.fixture
def mock_qr_scan(live_qr, monkeypatch):
    """Exercise the signed path with mock storage for device, date and GPS tests."""
    from app.services import qr_service
    from unittest.mock import MagicMock

    def prepare(database, subject, student, room):
        course = database.subjects.find_one.return_value
        course.update(
            professor_ids=[live_qr.teacher], students=[{"student_id": student}]
        )
        database.attendance.find_one = AsyncMock(return_value=None)
        collection = MagicMock(
            find_one=AsyncMock(return_value=None), create_index=AsyncMock()
        )
        monkeypatch.setattr(qr_service, "db", database)
        monkeypatch.setattr(qr_service, "qr_attendance_col", collection)
        monkeypatch.setattr(qr_service, "consume_nonce", AsyncMock(return_value=True))
        return live_qr(subject, room)

    return prepare
