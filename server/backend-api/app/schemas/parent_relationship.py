"""Schemas for secure parent-student relationships."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class RelationshipStatus(str, Enum):
    PENDING = "pending"
    VERIFIED = "verified"
    REVOKED = "revoked"


class GuardianInvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: str = Field(pattern=r"^[0-9a-fA-F]{24}$")
    recipient_email: EmailStr
    expires_in_hours: int = Field(
        default=24,
        ge=1,
        le=168,
    )


class GuardianInvitationResponse(BaseModel):
    token: str
    expires_at: datetime


class GuardianInvitationAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(
        min_length=32,
        max_length=256,
    )


class RelationshipRevoke(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        min_length=1,
        max_length=500,
    )


class ParentRelationshipResponse(BaseModel):
    id: str
    parent_id: str
    student_id: str
    institution_id: str
    status: RelationshipStatus
    created_at: datetime
    verified_at: datetime | None = None
    revoked_at: datetime | None = None
