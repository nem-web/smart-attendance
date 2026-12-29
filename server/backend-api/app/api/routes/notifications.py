"""
API routes for email notifications.
"""

from fastapi import APIRouter, BackgroundTasks, HTTPException, Depends, Query
import logging

from ...schemas.notifications import (
    SendAbsenceNotificationRequest,
    SendLowAttendanceWarningRequest,
    SendAssignmentReminderRequest,
    SendExamAlertRequest,
    SendCustomMessageRequest,
    BulkEmailResponse,
    EmailStatsResponse,
    PushSubscriptionRequest,
    PushUnsubscribeRequest,
)
from ...services import push_service
from ...services.notification_service import NotificationService
from ...core.security import get_current_user
from ...db.mongo import db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/notifications", tags=["Notifications"])


@router.post("/absence", response_model=BulkEmailResponse)
async def send_absence_notifications(
    payload: SendAbsenceNotificationRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Send absence notifications to students.

    Only teachers can send notifications.
    """
    if current_user.get("role") != "teacher":
        raise HTTPException(
            status_code=403, detail="Only teachers can send notifications"
        )

    teacher_id = str(current_user["id"])
    teacher_name = payload.teacher_name or current_user.get("name", "Your Teacher")

    # Send notifications
    result = await NotificationService.send_absence_notifications(
        student_emails=payload.student_emails,
        subject=payload.subject,
        date=payload.date,
        teacher_name=teacher_name,
        teacher_id=teacher_id,
    )

    return BulkEmailResponse(**result)


@router.post("/low-attendance", response_model=BulkEmailResponse)
async def send_low_attendance_warnings(
    warnings: list[SendLowAttendanceWarningRequest],
    current_user: dict = Depends(get_current_user),
):
    """
    Send low attendance warnings to students.

    Only teachers can send notifications.
    """
    if current_user.get("role") != "teacher":
        raise HTTPException(
            status_code=403, detail="Only teachers can send notifications"
        )

    # Validate warnings list size to prevent DoS
    if len(warnings) > 200:
        raise HTTPException(
            status_code=400, detail="Cannot send more than 200 warnings at once"
        )

    teacher_id = str(current_user["id"])

    # Convert warnings to dict format
    warnings_data = [
        {
            "student_email": w.student_email,
            "student_name": w.student_name,
            "subject": w.subject,
            "attendance_percentage": w.attendance_percentage,
            "threshold": w.threshold,
        }
        for w in warnings
    ]

    # Send warnings
    result = await NotificationService.send_low_attendance_warnings(
        warnings=warnings_data, teacher_id=teacher_id
    )

    return BulkEmailResponse(**result)


@router.post("/assignment", response_model=BulkEmailResponse)
async def send_assignment_reminders(
    payload: SendAssignmentReminderRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
):
    """
    Send assignment reminders to students.

    Only teachers can send notifications.
    """
    if current_user.get("role") != "teacher":
        raise HTTPException(
            status_code=403, detail="Only teachers can send notifications"
        )

    teacher_id = str(current_user["id"])
    teacher_name = payload.teacher_name or current_user.get("name", "Your Teacher")

    # Send reminders
    result = await NotificationService.send_assignment_reminders(
        student_emails=payload.student_emails,
        assignment_title=payload.assignment_title,
        subject=payload.subject,
        due_date=payload.due_date,
        teacher_name=teacher_name,
        teacher_id=teacher_id,
    )

    background_tasks.add_task(
        push_service.notify_students, payload.student_emails, "assignment"
    )

    return BulkEmailResponse(**result)


@router.post("/exam", response_model=BulkEmailResponse)
async def send_exam_alerts(
    payload: SendExamAlertRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
):
    """
    Send exam alerts to students.

    Only teachers can send notifications.
    """
    if current_user.get("role") != "teacher":
        raise HTTPException(
            status_code=403, detail="Only teachers can send notifications"
        )

    teacher_id = str(current_user["id"])

    # Send alerts
    result = await NotificationService.send_exam_alerts(
        student_emails=payload.student_emails,
        exam_name=payload.exam_name,
        subject=payload.subject,
        exam_date=payload.exam_date,
        time=payload.time,
        venue=payload.venue,
        teacher_id=teacher_id,
    )

    background_tasks.add_task(
        push_service.notify_students, payload.student_emails, "exam"
    )

    return BulkEmailResponse(**result)


@router.post("/custom", response_model=BulkEmailResponse)
async def send_custom_message(
    payload: SendCustomMessageRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Send custom message to students.

    Only teachers can send notifications.
    """
    if current_user.get("role") != "teacher":
        raise HTTPException(
            status_code=403, detail="Only teachers can send notifications"
        )

    teacher_id = str(current_user["id"])
    teacher_name = payload.teacher_name or current_user.get("name", "Your Teacher")

    # Send messages
    result = await NotificationService.send_custom_messages(
        student_emails=payload.student_emails,
        message_title=payload.message_title,
        message_body=payload.message_body,
        teacher_name=teacher_name,
        teacher_id=teacher_id,
    )

    return BulkEmailResponse(**result)


@router.get("/stats", response_model=EmailStatsResponse)
async def get_email_statistics(
    days: int = Query(default=30, ge=1, le=365),
    current_user: dict = Depends(get_current_user),
):
    """
    Get email statistics for the current teacher.

    Returns statistics for the last `days` days (default: 30).
    """
    if current_user.get("role") != "teacher":
        raise HTTPException(status_code=403, detail="Only teachers can view statistics")

    teacher_id = str(current_user["id"])

    stats = await NotificationService.get_email_stats(teacher_id, days)

    return EmailStatsResponse(**stats)


@router.get("/check-duplicate")
async def check_duplicate_email(
    notification_type: str,
    recipient_email: str,
    within_hours: int = Query(1, ge=1, le=168),  # 1 hour to 1 week
    current_user: dict = Depends(get_current_user),
):
    """
    Check if a similar email was recently sent to prevent spam.
    """
    if current_user.get("role") != "teacher":
        raise HTTPException(
            status_code=403, detail="Only teachers can check duplicates"
        )

    teacher_id = str(current_user["id"])

    is_duplicate = await NotificationService.check_duplicate_send(
        teacher_id=teacher_id,
        notification_type=notification_type,
        recipient_email=recipient_email,
        within_hours=within_hours,
    )

    return {"is_duplicate": is_duplicate}


# ============================================
# WEB PUSH SUBSCRIPTIONS
# ============================================


@router.get("/push/public-key")
async def get_push_public_key(current_user: dict = Depends(get_current_user)):
    """The VAPID public key a browser needs to subscribe."""
    if not push_service.is_configured():
        raise HTTPException(status_code=503, detail="Push is not set up")

    return {"public_key": push_service.VAPID_PUBLIC_KEY}


@router.post("/push/subscription", status_code=201)
async def subscribe_to_push(
    payload: PushSubscriptionRequest,
    current_user: dict = Depends(get_current_user),
):
    """Save this browser's push subscription for the current user."""
    if not push_service.is_allowed_endpoint(payload.endpoint):
        raise HTTPException(status_code=400, detail="Unsupported push endpoint")

    await push_service.save_subscription(
        current_user["id"], payload.endpoint, payload.keys.model_dump()
    )

    return {"message": "Subscribed"}


@router.delete("/push/subscription")
async def unsubscribe_from_push(
    payload: PushUnsubscribeRequest,
    current_user: dict = Depends(get_current_user),
):
    """Remove one of the current user's push subscriptions."""
    removed = await push_service.delete_subscription(
        current_user["id"], payload.endpoint
    )

    return {"removed": removed}


# ============================================
# IN-APP NOTIFICATION ENDPOINTS (NEW)
# ============================================


@router.get("/in-app/list", response_model=dict)
async def get_notifications(current_user: dict = Depends(get_current_user)):
    """
    Fetch all notifications for the current user.
    Returns notifications sorted by creation date (newest first).
    """
    from bson import ObjectId

    user_id = ObjectId(current_user["id"])

    try:
        # Fetch notifications sorted by created_at (descending)
        notifications_cursor = (
            db.notifications.find({"user_id": user_id}).sort("created_at", -1).limit(50)
        )

        notifications = []
        async for notif in notifications_cursor:
            notif["_id"] = str(notif["_id"])
            if "user_id" in notif:
                notif["user_id"] = str(notif["user_id"])

            if "created_at" in notif:
                if hasattr(notif["created_at"], "isoformat"):
                    notif["created_at"] = notif["created_at"].isoformat()
                else:
                    notif["created_at"] = str(notif["created_at"])

            # Recursive ObjectId serialization for metadata
            if "metadata" in notif and isinstance(notif["metadata"], dict):
                for k, v in notif["metadata"].items():
                    if isinstance(v, ObjectId):
                        notif["metadata"][k] = str(v)

            # Serialize any OTHER ObjectId fields at root level
            for k, v in notif.items():
                if isinstance(v, ObjectId) and k not in ["_id", "user_id"]:
                    notif[k] = str(v)

            notifications.append(notif)

        # Count unread notifications
        unread_count = await db.notifications.count_documents(
            {"user_id": user_id, "is_read": False}
        )

        return {
            "notifications": notifications,
            "total": len(notifications),
            "unread_count": unread_count,
        }
    except Exception as e:
        logger.error(f"Error fetching notifications: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to fetch notifications")


@router.delete("/in-app/delete-all")
async def delete_all_notifications(
    current_user: dict = Depends(get_current_user),
):
    """
    Delete all notifications for the current user.
    """
    from bson import ObjectId

    try:
        user_oid = ObjectId(current_user["id"])

        result = await db.notifications.delete_many({"user_id": user_oid})

        return {
            "message": f"Deleted {result.deleted_count} notifications",
            "count": result.deleted_count,
        }
    except Exception as e:
        logger.error(f"Error deleting all notifications: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to delete notifications")


@router.delete("/in-app/{notification_id}")
async def delete_notification(
    notification_id: str, current_user: dict = Depends(get_current_user)
):
    """
    Delete a notification.
    """
    from bson import ObjectId

    try:
        notif_oid = ObjectId(notification_id)
        user_oid = ObjectId(current_user["id"])

        result = await db.notifications.delete_one(
            {"_id": notif_oid, "user_id": user_oid}
        )

        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Notification not found")

        return {"message": "Notification deleted"}
    except Exception as e:
        logger.error(f"Error deleting notification: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to delete notification")
