# Secure Parentâ€“Student Relationships

## Overview

Implementation of issue #651: Verify and manage parent-to-student relationships.

This feature introduces a controlled, institution-scoped and auditable workflow for linking verified parent accounts to existing student records.

Parents cannot establish relationships by entering arbitrary student IDs. A relationship must be initiated by authorized institutional staff, accepted by the intended parent and approved before access to student information is permitted.

## 1. Relationship Lifecycle

```mermaid
flowchart TD
    A[Authorized Staff] --> B[Issue Guardian Invitation]
    B --> C[Parent Receives Invitation Token]
    C --> D[Verified Parent Accepts Invitation]
    D --> E[Pending Relationship]
    E --> F[Institution Staff Approval]
    F --> G[Verified Relationship]
    E --> H[Revoked Relationship]
    G --> H
    G --> I[Authorized Student Data Access]
    H --> J[Access Denied]
```

The relationship has three supported states:

| Status   | Description                                                |
| -------- | ---------------------------------------------------------- |
| Pending  | Invitation accepted but institutional approval is required |
| Verified | Relationship approved and eligible for authorized access   |
| Revoked  | Relationship terminated and subsequent access denied       |

Revoked relationships are retained for audit purposes.

## 2. Authorization Model

Institution membership is explicitly provisioned by a trusted server operator.

Self-reported college names are not used as authorization boundaries.

Guardian management requires:

- A verified teacher or admin account.
- An active institution membership.
- The `guardian_relationships:manage` permission.
- An existing student belonging to the relevant institution.

Parents must have verified accounts and may only accept invitations issued to their registered email addresses (matched case-insensitively with `strip().lower()`).

Both new-parent account registration (`POST /api/auth/register` with `role="parent"` and `invitation_token`) and existing-parent linking (`POST /api/parent-relationships/accept`) use the single unified `guardian_invitations` collection. Registering with a student-scoped invitation still forces `is_verified = False` and creates only a `pending` relationship (zero student data access until email verification and staff approval). The legacy `scripts/create_parent_invitation.py` CLI is deprecated and delegates to the unified store.

## 3. Database Collections

### institution_memberships

Stores trusted institution assignments.

Key fields:

- `user_id`
- `institution_id`
- `permissions`
- `active`
- `created_at`
- `provisioned_by`

A unique user index prevents duplicate memberships.

### guardian_invitations

Stores guardian relationship invitations.

Key fields:

- `token_hash`
- `student_id`
- `institution_id`
- `recipient_email`
- `issued_by`
- `created_at`
- `expires_at`
- `used_at`
- `accepted_by`

Invitation tokens are generated securely and stored as SHA-256 hashes rather than plaintext.

The default invitation lifetime is 24 hours, with an allowed range of 1â€“168 hours.

### parent_relationships

Stores relationships between parent and student accounts.

Key fields:

- `parent_id`
- `student_id`
- `institution_id`
- `invitation_id`
- `issued_by`
- `status`
- `created_at`
- `verified_at`
- `verified_by`
- `revoked_at`
- `revoked_by`
- `revocation_reason`

A unique compound index on `parent_id` and `student_id` prevents duplicate relationships while supporting multiple guardians per student and multiple students per parent.

### relationship_audit

Records relationship lifecycle events:

- `invitation_issued`
- `invitation_consumed_registration`
- `invitation_accepted`
- `relationship_approved`
- `relationship_revoked`

Audit records preserve actor, institution, student, invitation, relationship and timestamp information where applicable. Plaintext invitation tokens are never persisted in invitations or audit logs.

Indexes (including `guardian_invitation_unused_ttl` partial TTL index removing expired unused invitations while retaining consumed ones for audit provenance, and `relationship_audit_invitation`) are initialized at application startup in `app/main.py`.

All `/api/parent-relationships/*` routes enforce route-level SlowAPI rate limits (`RATE_LIMIT_PARENT_INVITE_CREATE`, `RATE_LIMIT_PARENT_INVITE_ACCEPT`, `RATE_LIMIT_PARENT_RELATIONSHIPS`).

## 4. API Contract

Base path: `/api/parent-relationships`

All endpoints require authentication.

| Method | Endpoint                     | Purpose                                              |
| ------ | ---------------------------- | ---------------------------------------------------- |
| POST   | `/invitations`               | Issue a guardian invitation                          |
| POST   | `/accept`                    | Accept an invitation                                 |
| GET    | `/pending`                   | Discover pending relationships within an institution |
| POST   | `/{relationship_id}/approve` | Approve a pending relationship                       |
| POST   | `/{relationship_id}/revoke`  | Revoke a relationship                                |
| GET    | `/me`                        | List the authenticated parent's relationships        |

### Issue Invitation

POST `/api/parent-relationships/invitations`

Example request:

```json
{
  "student_id": "507f1f77bcf86cd799439011",
  "recipient_email": "parent@example.com",
  "expires_in_hours": 24
}
```

Returns HTTP 201 with the invitation token and expiration timestamp.

The token must be delivered securely to the intended recipient. Automated invitation email delivery is outside this implementation.

### Accept Invitation

POST `/api/parent-relationships/accept`

```json
{
  "token": "<invitation-token>"
}
```

Returns HTTP 201 with a pending relationship.

Expired, previously consumed or incorrectly addressed invitations are rejected.

### Discover Pending Relationships

GET `/api/parent-relationships/pending?limit=50&offset=0`

Authorized staff can discover pending relationships within their institution.

Pagination supports a limit between 1 and 100 and a non-negative offset.

Students who no longer belong to the institution are excluded.

### Approve Relationship

POST `/api/parent-relationships/{relationship_id}/approve`

Transitions a pending relationship to verified after authorization and membership checks.

### Revoke Relationship

POST `/api/parent-relationships/{relationship_id}/revoke`

```json
{
  "reason": "Guardian access withdrawn"
}
```

Revocation blocks subsequent verified relationship checks while preserving audit history.

### List Parent Relationships

GET `/api/parent-relationships/me`

Returns only relationships belonging to the authenticated parent.

Pending and revoked relationships may be listed as relationship metadata but do not grant access to student records.

## 5. Security Guarantees

The implementation includes:

- Server-side role and account verification.
- Explicit institution-based authorization.
- Secure invitation token generation and hashing.
- Recipient-bound and single-use invitations.
- Invitation expiration validation.
- Duplicate relationship prevention.
- Transactional invitation acceptance and lifecycle updates.
- Cross-institution access restrictions.
- Relationship approval before student data access.
- Revocation and audit history preservation.
- Concurrent acceptance protection.

MongoDB transactions require a replica set or another deployment supporting transactions.

## 6. Institution Provisioning

From `server/backend-api`, a trusted operator can provision an existing verified student, teacher, or admin account:

```bash
python -m scripts.provision_institution_member USER_ID INSTITUTION_ID
```

To authorize an existing verified teacher or admin to manage guardian relationships:

```bash
python -m scripts.provision_institution_member USER_ID INSTITUTION_ID --guardian-manager
```

Replace the placeholders with valid MongoDB ObjectIds.

The provisioning utility rejects nonexistent accounts, unverified accounts, unsupported roles, invalid identifiers and duplicate memberships.

Guardian management permission cannot be granted to students.

The institution identifier must be supplied from a trusted institutional source. This implementation does not introduce a separate institution registry or a public provisioning endpoint.

## 7. Integration with Future Parent Features

Future parent dashboard and reporting endpoints must use the authorization helper:

```python
from app.services.guardian_access import require_verified_relationship

relationship = await require_verified_relationship(
    db,
    parent_id=current_user["id"],
    student_id=student_id,
)
```

This helper checks the verified parent account, verified relationship and current student institution membership.

Relationship discovery or possession of a student identifier alone must not authorize access to student records.

> **ID mapping note for #652:** `parent_relationships.student_id` stores **`db.students._id`**, while canonical daily attendance (`server/backend-api/ATTENDANCE.md`, `attendance.student_id`, and subject rosters) stores **`db.users._id`**. After calling `require_verified_relationship()`, look up the student document and resolve `student["userId"]` before querying attendance records.

Parent dashboard aggregation, attendance report delivery and messaging are outside the scope of issue #651.

## 8. Testing

The implementation introduces 52 tests covering:

| Test file                        | Cases |
| -------------------------------- | ----: |
| test_parent_relationships.py     |    15 |
| test_parent_relationship_api.py  |     9 |
| test_guardian_security.py        |     8 |
| test_guardian_discovery.py       |    11 |
| test_institution_provisioning.py |     9 |
| Total                            |    52 |

Coverage includes authorization, invitation expiry, recipient validation, duplicate and concurrent acceptance, approval, revocation, audit history, multiple guardians, multiple students, institution transfer and pagination.

Existing forgot-password and resend-verification test fixtures were also corrected to restore temporary MongoDB module mocks after each test, preventing cross-test contamination.

### Local Verification Results

| Check                                   | Result     |
| --------------------------------------- | ---------- |
| Backend regression suite                | 438 passed |
| Failed tests in final run               | 0          |
| Skipped tests                           | 2          |
| Overall coverage                        | 66.25%     |
| Required coverage                       | 28%        |
| Parent relationship service coverage    | 96%        |
| Relationship lifecycle service coverage | 83%        |
| Guardian access service coverage        | 92%        |
| Guardian discovery service coverage     | 82%        |
| Institution access service coverage     | 81%        |
| Ruff linting                            | Passed     |
| Ruff formatting                         | Passed     |

Run tests from `server/backend-api`:

```bash
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

Integration tests must use an isolated test database because fixtures drop and recreate database contents.

## 9. Limitations and Operational Notes

- Two existing authentication integration tests remain skipped due to documented Motor event-loop issues.
- An existing attendance-device audit ordering test failed intermittently during regression testing but passed independently and in the final suite. Its implementation was not modified.
- The provisioning function was validated through integration tests. Standalone CLI database connectivity was not verified against the local non-TLS MongoDB environment because the existing application client uses TLS configuration.
- Production MongoDB TLS configuration remains unchanged.
- Institution identifiers are trusted operator inputs; a separate institution registry and membership administration workflow are not included.
- Revocation prevents subsequent authorized access checks. It does not retroactively cancel requests already authorized and in progress.
- Future student-data endpoints must explicitly integrate the verified relationship authorization helper.

## 10. Related Issues

- #650 â€” Parent account onboarding and invitation foundation.
- #651 â€” Secure parent-to-student relationship management.
- #652 â€” Future parent-facing functionality consuming verified relationships.

This implementation establishes the authorization and relationship foundation without exposing student attendance data through the existing parent dashboard.
