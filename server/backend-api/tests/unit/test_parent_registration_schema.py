import pytest
from pydantic import ValidationError

from app.schemas.auth import RegisterRequest


def registration_data(role):
    return {
        "role": role,
        "name": "Test User",
        "email": "user@example.com",
        "password": "TestPassword123",
        "college_name": "Test College",
    }


@pytest.mark.parametrize("role", ["student", "teacher", "parent"])
def test_supported_registration_roles(role):
    payload = RegisterRequest(**registration_data(role))
    assert payload.role == role


@pytest.mark.parametrize("role", ["admin", "guardian", "unknown", ""])
def test_unsupported_registration_roles(role):
    with pytest.raises(ValidationError):
        RegisterRequest(**registration_data(role))


def test_parent_registration_accepts_invitation():
    data = registration_data("parent")
    data["invitation_token"] = "sample-invitation-token"

    payload = RegisterRequest(**data)

    assert payload.invitation_token == "sample-invitation-token"


@pytest.mark.parametrize("role", ["student", "teacher"])
def test_existing_roles_do_not_require_invitation(role):
    payload = RegisterRequest(**registration_data(role))
    assert payload.invitation_token is None
