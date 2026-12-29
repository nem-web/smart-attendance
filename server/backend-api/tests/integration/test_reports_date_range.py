import csv
import io
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from bson import ObjectId
from httpx import AsyncClient

TEACHER, ASHA, RAVI, NEW = (ObjectId() for _ in range(4))


@pytest_asyncio.fixture
async def subject_id(db):
    """Two verified students and one who is not verified."""
    subject_id = ObjectId()
    empty = {"present": 0, "absent": 0, "total": 0}
    await db.users.insert_many(
        [
            {"_id": sid, "name": name, "email": f"{name}@example.test"}
            for sid, name in ((ASHA, "Asha"), (RAVI, "Ravi"), (NEW, "New"))
        ]
    )
    await db.subjects.insert_one(
        {
            "_id": subject_id,
            "name": "Maths",
            "code": "M1",
            "professor_ids": [TEACHER],
            "students": [
                {"student_id": ASHA, "verified": True, "attendance": dict(empty)},
                {"student_id": RAVI, "verified": True, "attendance": dict(empty)},
                {"student_id": NEW, "verified": False, "attendance": dict(empty)},
            ],
        }
    )
    return str(subject_id)


@pytest_asyncio.fixture
async def headers(login_teacher):
    return await login_teacher(TEACHER)


async def confirm(client, headers, subject_id, day, present, absent):
    response = await client.post(
        "/attendance/confirm",
        headers=headers,
        json={
            "subject_id": subject_id,
            "date": day,
            "present_students": [str(s) for s in present],
            "absent_students": [str(s) for s in absent],
        },
    )
    assert response.status_code == 200


async def preview(client, headers, subject_id, **dates):
    response = await client.get(
        "/reports/preview", headers=headers, params={"subject_id": subject_id, **dates}
    )
    assert response.status_code == 200
    body = response.json()
    counts = {s["name"]: (s["present"], s["absent"]) for s in body["students"]}
    return counts, body["days_without_details"]


@pytest_asyncio.fixture
async def three_days(client, headers, subject_id):
    await confirm(client, headers, subject_id, "2026-01-05", [ASHA, RAVI], [NEW])
    await confirm(client, headers, subject_id, "2026-01-06", [ASHA], [RAVI, NEW])
    await confirm(client, headers, subject_id, "2026-01-07", [RAVI], [ASHA, NEW])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dates, asha, ravi",
    [
        ({}, (2, 1), (2, 1)),
        ({"start_date": "2026-01-06"}, (1, 1), (1, 1)),
        ({"end_date": "2026-01-06"}, (2, 0), (1, 1)),
        ({"start_date": "2026-01-06", "end_date": "2026-01-06"}, (1, 0), (0, 1)),
        ({"start_date": "2026-01-05", "end_date": "2026-01-07"}, (2, 1), (2, 1)),
        ({"start_date": "2026-02-01"}, (0, 0), (0, 0)),
    ],
)
async def test_preview_and_csv_use_the_same_days(
    client: AsyncClient, headers, subject_id, three_days, dates, asha, ravi
):
    assert await preview(client, headers, subject_id, **dates) == (
        {"Asha": asha, "Ravi": ravi},
        0,
    )

    response = await client.get(
        "/reports/export/csv",
        headers=headers,
        params={"subject_id": subject_id, **dates},
    )
    assert response.status_code == 200
    rows = {
        r["Student Name"]: (int(r["Attended"]), int(r["Total Classes"]))
        for r in csv.DictReader(io.StringIO(response.text))
    }
    assert rows == {"Asha": (asha[0], sum(asha)), "Ravi": (ravi[0], sum(ravi))}


@pytest.mark.asyncio
async def test_report_still_works_after_the_logs_expire(
    client: AsyncClient, db, headers, subject_id, three_days
):
    await db.attendance_logs.delete_many({})
    counts, missing = await preview(
        client, headers, subject_id, start_date="2026-01-06"
    )
    assert (counts, missing) == ({"Asha": (1, 1), "Ravi": (1, 1)}, 0)


@pytest.mark.asyncio
async def test_days_from_before_the_record(
    client: AsyncClient, db, headers, subject_id
):
    """One old day is still in the logs. For the other one nothing is left."""
    oid = ObjectId(subject_id)
    await db.attendance_daily.insert_one(
        {"subjectId": oid, "daily": {"2025-12-01": {}, "2025-12-02": {}}}
    )
    await db.attendance_logs.insert_one(
        {
            "subjectId": oid,
            "date": "2025-12-02",
            "createdAt": datetime.now(timezone.utc),
            "students": [
                {"studentId": ASHA},
                {"studentId": RAVI, "isProxy": True},
            ],
        }
    )
    counts, missing = await preview(
        client, headers, subject_id, start_date="2025-12-01"
    )
    assert (counts, missing) == ({"Asha": (1, 0), "Ravi": (0, 1)}, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", ["preview", "export/csv", "export/pdf", "export/combined-pdf"]
)
async def test_bad_dates_are_rejected(client: AsyncClient, headers, subject_id, path):
    async def status(**dates):
        params = {"subject_id": subject_id, **dates}
        r = await client.get(f"/reports/{path}", headers=headers, params=params)
        return r.status_code

    assert await status(start_date="2026-01-07", end_date="2026-01-06") == 400
    assert await status(start_date="07/01/2026") == 422
    assert await status(start_date="2026-01-06", end_date="2026-01-06") == 200


@pytest.mark.asyncio
async def test_only_a_teacher_of_the_subject_sees_the_preview(
    client: AsyncClient, subject_id, login_teacher
):
    response = await client.get(
        "/reports/preview",
        headers=await login_teacher(ObjectId()),
        params={"subject_id": subject_id},
    )
    assert response.status_code == 403
