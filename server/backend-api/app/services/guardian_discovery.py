"""Institution-scoped discovery of pending guardian relationships."""

from fastapi import HTTPException

from app.services.institution_access import require_guardian_staff


async def list_pending_relationships(
    db,
    *,
    staff_id,
    limit=50,
    offset=0,
):
    """Return pending relationships for current institution students."""

    if not 1 <= limit <= 100 or offset < 0:
        raise HTTPException(
            status_code=400,
            detail="Invalid pagination parameters",
        )

    membership = await require_guardian_staff(
        db,
        staff_id,
    )

    institution_id = membership["institution_id"]

    pipeline = [
        {
            "$match": {
                "institution_id": institution_id,
                "status": "pending",
            }
        },
        {
            "$lookup": {
                "from": "students",
                "localField": "student_id",
                "foreignField": "_id",
                "as": "student",
            }
        },
        {"$unwind": "$student"},
        {
            "$lookup": {
                "from": "institution_memberships",
                "localField": "student.userId",
                "foreignField": "user_id",
                "as": "student_membership",
            }
        },
        {"$unwind": "$student_membership"},
        {
            "$match": {
                "student_membership.institution_id": institution_id,
                "student_membership.active": True,
            }
        },
        {
            "$lookup": {
                "from": "users",
                "localField": "student.userId",
                "foreignField": "_id",
                "as": "student_account",
            }
        },
        {"$unwind": "$student_account"},
        {
            "$match": {
                "student_account.role": "student",
            }
        },
        {"$sort": {"created_at": -1, "_id": -1}},
        {"$skip": offset},
        {"$limit": limit},
        {
            "$project": {
                "student": 0,
                "student_membership": 0,
                "student_account": 0,
            }
        },
    ]

    return await db.parent_relationships.aggregate(pipeline).to_list(length=limit)
