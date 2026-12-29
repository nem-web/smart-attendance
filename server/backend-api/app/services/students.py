from app.db.mongo import db
from bson import ObjectId


async def get_student_profile(user_id: str):
    # 1. Get user document
    user = await db["users"].find_one({"_id": ObjectId(user_id)})
    if not user:
        return None

    # 2. Get student document
    student = await db["students"].find_one({"userId": ObjectId(user_id)})
    if not student:
        return None

    present = absent = 0

    # 4. Populate subjects (ObjectId → subject objects)
    subject_ids = student.get("subjects", [])

    subjects = []
    if subject_ids:
        subject_cursor = db["subjects"].find({"_id": {"$in": subject_ids}})
        courses = [sub async for sub in subject_cursor]
        for sub in courses:
            for entry in sub.get("students", []):
                if str(entry.get("student_id")) == str(student["userId"]):
                    att = entry.get("attendance", {})
                    present += att.get("present", 0)
                    absent += att.get("absent", 0)
        subjects = [
            {
                "_id": str(sub["_id"]),
                "name": sub.get("name"),
                "code": sub.get("code"),
            }
            for sub in courses
        ]

    attendance_summary = await build_attendance_summary(student, present, absent)
    # 5. Build clean API-safe profile
    profile = {
        "id": str(student["_id"]),
        "userId": str(student["userId"]),
        "name": user.get("name"),
        "email": user.get("email"),
        "branch": student.get("branch"),
        "roll": student.get("roll"),
        "year": student.get("year"),
        "subjects": subjects,  # ✅ populated & serialized
        "avatarUrl": student.get("avatarUrl"),
        "image_url": student.get("image_url"),
        "attendance": attendance_summary,
        "recent_attendance": attendance_summary["recent_attendance"],
        # Return only public key metadata, not the key itself if not needed
        "webauthn_credentials": [
            {
                "credential_id": cred["credential_id"],
                "created_at": cred["created_at"].isoformat()
                if cred.get("created_at")
                else None,
            }
            for cred in user.get("webauthn_credentials", [])
        ],
    }

    return profile


async def build_attendance_summary(student, present, absent):
    # Match /me/subjects for counts. Keep legacy history visible during rollout.
    q = {
        "$or": [
            {
                "student_id": student["userId"],
                "subject_id": {"$in": student.get("subjects", [])},
            },
            {"student_id": student["_id"], "period": {"$ne": 0}},
        ]
    }
    total_classes = present + absent
    percentage = round((present / total_classes) * 100, 2) if total_classes else 0
    forecasted_score = 2 if percentage < 50 else 5

    # Last 5 attendance records
    recent_cursor = db["attendance"].find(q).sort("date", -1).limit(5)

    recent = []
    async for r in recent_cursor:
        recent.append(
            {
                "id": str(r["_id"]),
                "date": r.get("date"),
                "period": r.get("period"),
                "present": r.get("present"),
                "class_id": str(r["class_id"]) if r.get("class_id") else None,
            }
        )

    return {
        "total_classes": total_classes,
        "present": present,
        "absent": absent,
        "percentage": percentage,
        "forecasted_score": forecasted_score,
        "recent_attendance": recent,
    }
