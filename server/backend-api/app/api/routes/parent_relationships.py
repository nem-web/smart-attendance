"""REST endpoints for secure guardian relationship management."""

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.core.config import (
    RATE_LIMIT_PARENT_INVITE_ACCEPT,
    RATE_LIMIT_PARENT_INVITE_CREATE,
    RATE_LIMIT_PARENT_RELATIONSHIPS,
)
from app.core.limiter import get_default_rate_limit_key, limiter
from app.core.security import get_current_user
from app.db import mongo
from app.schemas.parent_relationship import (
    GuardianInvitationAccept,
    GuardianInvitationCreate,
    GuardianInvitationResponse,
    ParentRelationshipResponse,
    RelationshipRevoke,
)
from app.services.guardian_access import list_parent_relationships
from app.services.guardian_discovery import list_pending_relationships
from app.services.parent_relationship import (
    accept_guardian_invitation,
    issue_guardian_invitation,
)
from app.services.relationship_lifecycle import (
    approve_relationship,
    revoke_relationship,
)

router = APIRouter(
    prefix="/parent-relationships",
    tags=["Parent Relationships"],
)


def serialize_relationship(relationship):
    """Convert a MongoDB relationship into a safe API response."""

    return {
        "id": str(relationship["_id"]),
        "parent_id": str(relationship["parent_id"]),
        "student_id": str(relationship["student_id"]),
        "institution_id": str(relationship["institution_id"]),
        "status": relationship["status"],
        "created_at": relationship["created_at"],
        "verified_at": relationship.get("verified_at"),
        "revoked_at": relationship.get("revoked_at"),
    }


@router.post(
    "/invitations",
    response_model=GuardianInvitationResponse,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(
    RATE_LIMIT_PARENT_INVITE_CREATE,
    key_func=get_default_rate_limit_key,
    override_defaults=True,
)
async def create_invitation(
    request: Request,
    response: Response,
    payload: GuardianInvitationCreate,
    current_user: dict = Depends(get_current_user),
):
    """Issue a unified invitation for an existing student (teacher or admin)."""

    return await issue_guardian_invitation(
        mongo.db,
        staff_id=current_user["id"],
        student_id=payload.student_id,
        recipient_email=payload.recipient_email,
        expires_in_hours=payload.expires_in_hours,
    )


@router.post(
    "/accept",
    response_model=ParentRelationshipResponse,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(
    RATE_LIMIT_PARENT_INVITE_ACCEPT,
    key_func=get_default_rate_limit_key,
    override_defaults=True,
)
async def accept_invitation(
    request: Request,
    response: Response,
    payload: GuardianInvitationAccept,
    current_user: dict = Depends(get_current_user),
):
    """Accept an invitation and create a pending relationship."""

    relationship = await accept_guardian_invitation(
        mongo.db,
        parent_id=current_user["id"],
        token=payload.token,
    )

    return serialize_relationship(relationship)


@router.get(
    "/pending",
    response_model=list[ParentRelationshipResponse],
)
@limiter.limit(
    RATE_LIMIT_PARENT_RELATIONSHIPS,
    key_func=get_default_rate_limit_key,
    override_defaults=True,
)
async def get_pending_relationships(
    request: Request,
    response: Response,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    """List pending relationships within the staff member's institution."""

    relationships = await list_pending_relationships(
        mongo.db,
        staff_id=current_user["id"],
        limit=limit,
        offset=offset,
    )

    return [serialize_relationship(relationship) for relationship in relationships]


@router.post(
    "/{relationship_id}/approve",
    response_model=ParentRelationshipResponse,
)
@limiter.limit(
    RATE_LIMIT_PARENT_RELATIONSHIPS,
    key_func=get_default_rate_limit_key,
    override_defaults=True,
)
async def approve_guardian_relationship(
    request: Request,
    response: Response,
    relationship_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Approve a pending guardian relationship."""

    relationship = await approve_relationship(
        mongo.db,
        staff_id=current_user["id"],
        relationship_id=relationship_id,
    )

    return serialize_relationship(relationship)


@router.post(
    "/{relationship_id}/revoke",
    response_model=ParentRelationshipResponse,
)
@limiter.limit(
    RATE_LIMIT_PARENT_RELATIONSHIPS,
    key_func=get_default_rate_limit_key,
    override_defaults=True,
)
async def revoke_guardian_relationship(
    request: Request,
    response: Response,
    relationship_id: str,
    payload: RelationshipRevoke,
    current_user: dict = Depends(get_current_user),
):
    """Revoke a guardian relationship."""

    relationship = await revoke_relationship(
        mongo.db,
        staff_id=current_user["id"],
        relationship_id=relationship_id,
        reason=payload.reason,
    )

    return serialize_relationship(relationship)


@router.get(
    "/me",
    response_model=list[ParentRelationshipResponse],
)
@limiter.limit(
    RATE_LIMIT_PARENT_RELATIONSHIPS,
    key_func=get_default_rate_limit_key,
    override_defaults=True,
)
async def get_my_relationships(
    request: Request,
    response: Response,
    current_user: dict = Depends(get_current_user),
):
    """List relationships belonging to the authenticated parent."""

    return await list_parent_relationships(
        mongo.db,
        parent_id=current_user["id"],
    )
