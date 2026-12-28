import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.api.deps import get_current_teacher
from app.api.routes.calendar_import import router as calendar_import_router


@pytest.fixture
def client():
    test_app = FastAPI()
    test_app.include_router(calendar_import_router, prefix="/api")

    teacher_oid = ObjectId()

    def override_teacher():
        return {"teacher": {"_id": teacher_oid, "userId": "teacher-123"}}

    test_app.dependency_overrides[get_current_teacher] = override_teacher
    with TestClient(test_app) as test_client:
        yield test_client
    test_app.dependency_overrides.clear()


def _make_cursor(docs):
    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=docs)
    return cursor


def test_preview_valid_csv(client):
    csv_bytes = (
        "type,day,start_time,end_time,subject,subject_id,room,date,name\n"
        "timetable,Mon,09:00,10:00,Maths,sub-1,R101,,\n"
        "holiday,,,,,,,2026-01-26,Republic Day\n"
        "exam,,,,,,,2026-03-15,Maths Final\n"
    ).encode("utf-8")

    with patch("app.api.routes.calendar_import.db") as mock_db:
        mock_db.holidays.find.return_value = _make_cursor([])
        mock_db.exams.find.return_value = _make_cursor([])
        mock_db.__getitem__.return_value.find.return_value = _make_cursor([])

        res = client.post(
            "/api/schedule/import/preview",
            files={"file": ("calendar.csv", csv_bytes, "text/csv")},
        )

    assert res.status_code == 200
    data = res.json()
    assert data["summary"]["timetable_count"] == 1
    assert data["summary"]["holiday_count"] == 1
    assert data["summary"]["exam_count"] == 1
    assert data["summary"]["can_confirm"] is True


def test_preview_valid_xlsx(client):
    wb = Workbook()
    ws = wb.active
    ws.append(["type", "date", "name"])
    ws.append(["holiday", "2026-08-15", "Independence Day"])
    buf = io.BytesIO()
    wb.save(buf)

    with patch("app.api.routes.calendar_import.db") as mock_db:
        mock_db.holidays.find.return_value = _make_cursor([])
        mock_db.exams.find.return_value = _make_cursor([])
        mock_db.__getitem__.return_value.find.return_value = _make_cursor([])

        res = client.post(
            "/api/schedule/import/preview",
            files={
                "file": (
                    "holidays.xlsx",
                    buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )

    assert res.status_code == 200
    assert res.json()["summary"]["holiday_count"] == 1


def test_preview_rejects_unsupported_file_type(client):
    res = client.post(
        "/api/schedule/import/preview",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert res.status_code == 400
    assert "Unsupported file type" in res.json()["detail"]


def test_preview_detects_holiday_exam_overlap(client):
    csv_bytes = (
        "type,date,name\nholiday,2026-03-15,Holi\nexam,2026-03-15,Maths Final\n"
    ).encode("utf-8")

    with patch("app.api.routes.calendar_import.db") as mock_db:
        mock_db.holidays.find.return_value = _make_cursor([])
        mock_db.exams.find.return_value = _make_cursor([])
        mock_db.__getitem__.return_value.find.return_value = _make_cursor([])

        res = client.post(
            "/api/schedule/import/preview",
            files={"file": ("overlap.csv", csv_bytes, "text/csv")},
        )

    assert res.status_code == 200
    data = res.json()
    assert data["summary"]["can_confirm"] is False
    assert any(err["type"] == "overlap" for err in data["errors"])


def test_confirm_persists_valid_records(client):
    payload = {
        "timetable": [],
        "holidays": [{"date": "2026-10-02", "name": "Gandhi Jayanti"}],
        "exams": [{"date": "2026-11-10", "name": "Mid Sem"}],
    }

    with patch("app.api.routes.calendar_import.db") as mock_db:
        mock_db.holidays.find.return_value = _make_cursor([])
        mock_db.exams.find.return_value = _make_cursor([])
        mock_db.__getitem__.return_value.find.return_value = _make_cursor([])
        mock_db.holidays.insert_one = AsyncMock(
            return_value=MagicMock(inserted_id=ObjectId())
        )
        mock_db.exams.insert_one = AsyncMock(
            return_value=MagicMock(inserted_id=ObjectId())
        )

        res = client.post("/api/schedule/import/confirm", json=payload)

    assert res.status_code == 201
    assert res.json()["imported"] == {"timetable": 0, "holidays": 1, "exams": 1}


def test_confirm_rolls_back_on_partial_failure(client):
    payload = {
        "timetable": [],
        "holidays": [{"date": "2026-10-02", "name": "Gandhi Jayanti"}],
        "exams": [{"date": "2026-11-10", "name": "Mid Sem"}],
    }
    inserted_holiday_id = ObjectId()

    with patch("app.api.routes.calendar_import.db") as mock_db:
        mock_db.holidays.find.return_value = _make_cursor([])
        mock_db.exams.find.return_value = _make_cursor([])
        mock_db.__getitem__.return_value.find.return_value = _make_cursor([])
        mock_db.holidays.insert_one = AsyncMock(
            return_value=MagicMock(inserted_id=inserted_holiday_id)
        )
        mock_db.exams.insert_one = AsyncMock(
            side_effect=RuntimeError("db write failed")
        )
        mock_db.holidays.delete_many = AsyncMock()

        with pytest.raises(RuntimeError, match="db write failed"):
            client.post("/api/schedule/import/confirm", json=payload)

        mock_db.holidays.delete_many.assert_awaited_once_with(
            {"_id": {"$in": [inserted_holiday_id]}}
        )
