# Issue #642 — Auditable Attendance Security Events Design (Stage 1.1 Refined)

- **Repository:** `nem-web/smart-attendance`
- **Issue:** `#642` — `[Security] Persist auditable attendance security events`
- **Branch:** `feat/642-attendance-security-audit` (based on `upstream/main` `fbf1289e26874511f4840d25b188b06b1863627c`)
- **Status:** Stage 1.1 Refined Design — Pending Maintainer Agreement (No implementation started)

> **Decision Labels Used Throughout:**
> - **[Verified existing behavior]** — Directly observed in the repository at `fbf1289e`.
> - **[Proposed design]** — Concrete engineering proposal for Stage 2.
> - **[Maintainer approval required]** — Requires explicit maintainer sign-off before Stage 2.
> - **[Deferred implementation decision]** — Intentionally deferred until post-MVP or dependent PRs land.

---

## 1. Confirmed Repository Findings

- **Authentication & Role Resolution** `[Verified existing behavior]`:
  - `app/core/security.py` (`get_current_user`) decodes JWTs, checks `session_id` against `users.current_active_session` (`hash_session_id`), and exposes `role` (`student`, `teacher`, `admin`, `parent`).
  - `app/api/deps.py` (`get_current_teacher`) enforces `role == "teacher"` and resolves `db.teachers`.
  - No `institution_id` multi-tenancy model or institution-scoped admin authorization exists in `users`, `students`, `teachers`, or `subjects`.
- **Correlation IDs** `[Verified existing behavior]`:
  - `app/middleware/correlation.py` (`CorrelationIdMiddleware`) in both `backend-api` and `ml-service` reads `X-Correlation-ID` (or generates UUIDv4), binds `correlation_id` to `request.state.correlation_id` and `structlog.contextvars`, and returns `X-Correlation-ID`.
  - `CorrelationIdMiddleware` currently accepts arbitrary untrusted `X-Correlation-ID` strings without format validation.
  - `app/services/ml_client.py` (`MLClient._make_request`) does **not** forward `X-Correlation-ID` to `ml-service`. Socket.IO handlers (`attendance_socket_service.py`) and scheduled jobs (`app/core/scheduler.py`) do not run inside HTTP `CorrelationIdMiddleware`.
- **Device Lifecycle (#638)** `[Verified existing behavior]`:
  - `app/services/attendance_device_service.py` owns `REGISTRY = "attendance_device_credentials"` and `AUDIT = "attendance_device_audit"` (`_audit()`).
  - `get_status()` directly queries `db.attendance_device_audit` (`{"user_id": user_id}`, sorted by `created_at DESC`, limit `20`) to return the student's `history` via `GET /api/webauthn/device/status`.
  - `enroll_or_replace()` and `revoke_active()` perform sequential non-transactional updates across `attendance_device_credentials`, `users.webauthn_credentials`, and `attendance_device_audit`.
  - Legacy `X-Device-ID` binding against `users.trusted_device_id` remains active in `app/api/routes/attendance.py` (`/attendance/mark`).
- **QR Attendance (#597 / #615)** `[Verified existing behavior]`:
  - `app/api/routes/qr.py` and `app/services/qr_service.py` (`generate_qr_for_course`, `validate_qr_and_mark`) validate signed QR JWTs (`app/utils/qr_token.py`) and consume/release nonces via `app/db/nonce_store.py` (Redis or `qr_nonces` Mongo TTL).
  - Legacy QR & Socket.IO flows live in `attendance.py` (`/attendance/qr-scan`) and `attendance_socket_service.py` (`handle_scan_qr`).
- **Canonical Attendance (#592)** `[Verified existing behavior]`:
  - `app/services/attendance_ledger.py` (`record_marks()`) is the single authoritative writer to `db.attendance` (`_id = mark_id(subject, student, day)`, `subject_id`, `student_id`, `date`, `period`, `present`, `marked_by`), using `db.client.start_session()` and `session.with_transaction(...)`.
- **Face, Liveness & ML** `[Verified existing behavior]`:
  - `attendance.py` (`/attendance/mark`) calls `MLClient.detect_faces()` and `MLClient.batch_match()`. `server/ml-service/app/api/routes/face_recognition.py` runs `detect_faces`, `is_live` (`app/ml/liveness.py`), and `get_face_embedding`.
  - Timeouts, HTTP errors, missing `ML_API_KEY`, and `ERROR_PROCESSING` are technical failures, distinct from `is_live == False` (`spoof`) or low-confidence mismatches.

---

## 2. Final Proposed Event Schema (`attendance_security_events`)

`[Proposed design]` `[Maintainer approval required]`

| Field | Type | Required | Description / Validation |
|---|---|---|---|
| `_id` | `ObjectId` | Yes | MongoDB primary key (unique per document) |
| `event_id` | `str` (UUIDv4) | Yes | Stable application/API event identifier (unique index) |
| `schema_version` | `int` | Yes | Integer `1` |
| `event_type` | `str` (Enum) | Yes | Normalized `<domain>.<action>` (Section 3) |
| `category` | `str` (Enum) | Yes | `security_rejection` \| `technical_failure` \| `administrative_decision` \| `lifecycle` \| `verification_outcome` |
| `outcome_status` | `str` (Enum) | Yes | `attempted` \| `succeeded` \| `rejected` \| `failed` \| `fallback` |
| `occurred_at` | `datetime` (UTC) | Yes | Timezone-aware UTC (`datetime.now(timezone.utc)`) |
| `actor_type` | `str` (Enum) | Yes | `user` \| `system` \| `service` \| `anonymous` |
| `actor_role` | `str \| None` | Nullable | `student` \| `teacher` \| `admin` \| `parent` \| `None` |
| `actor_id` | `ObjectId \| str \| None` | Nullable | Authenticated user ID or service identifier (`None` for `anonymous`) |
| `student_id` | `ObjectId \| None` | Nullable | Affected student `users._id` when applicable |
| `institution_id` | `str \| None` | Nullable | Always `None` currently; reserved for future tenancy (`[Deferred implementation decision]`) |
| `subject_id` | `ObjectId \| None` | Nullable | Canonical `db.subjects._id` reference |
| `attendance_session_id` | `str \| None` | Nullable | Live QR/Socket.IO attendance session ID (distinct from JWT auth `session_id`) |
| `auth_session_id_hash` | `str \| None` | Nullable | Keyed HMAC/SHA-256 prefix of JWT `session_id` if needed (`None` by default) |
| `attendance_id` | `str \| ObjectId \| None` | Nullable | Canonical `db.attendance._id` (`mark_id(subject_id, student_id, date)`) per #592 |
| `reason_code` | `str` | Yes | Normalized uppercase reason constant (e.g. `QR_NONCE_REPLAY`) |
| `correlation_id` | `str \| None` | Nullable | Validated request/socket/task correlation ID |
| `source` | `str` | Yes | Producer identifier (e.g. `webauthn`, `qr_service`, `attendance_mark`, `ml_client`, `admin`) |
| `idempotency_key` | `str \| None` | Nullable | Producer-scoped deterministic key `<source>:<event_type>:<scope_key>` |
| `metadata` | `dict` | Yes (`{}`) | Strict Pydantic allowlist per event family (Section 7) |

- **Why keep `event_id` alongside MongoDB `_id`?** `[Proposed design]`: MongoDB `_id` (`ObjectId`) is the internal storage primary key, whereas `event_id` (UUIDv4 string) provides a transport-safe external API identifier without exposing `ObjectId` creation timestamps/counters and allows pre-generation before `insert_one` retries.

---

## 3. Event Taxonomy (24 Normalized Events)

`[Proposed design]` `[Maintainer approval required]`

| `event_type` | `category` | `actor_type` | `outcome_status` | `reason_code` | References | Allowlisted `metadata` |
|---|---|---|---|---|---|---|
| `device.registered` | `lifecycle` | `user` (`student`) | `succeeded` | `DEVICE_ENROLLED` | `actor_id`, `student_id` | `credential_id_hmac` |
| `device.replaced` | `lifecycle` | `user` (`student`) | `succeeded` | `DEVICE_REPLACED` | `actor_id`, `student_id` | `credential_id_hmac`, `previous_credential_id_hmac` |
| `device.revoked` | `lifecycle` | `user` (`student`\|`admin`) | `succeeded` | `DEVICE_REVOKED` | `actor_id`, `student_id` | `credential_id_hmac`, `action_note` |
| `device.unregistered_attempt` | `security_rejection` | `user` (`student`) | `rejected` | `DEVICE_UNREGISTERED` | `actor_id`, `student_id`, `subject_id` | `verification_method` |
| `device.unauthorized_attempt` | `security_rejection` | `user` (`student`) | `rejected` | `DEVICE_MISMATCH` \| `DEVICE_INACTIVE` | `actor_id`, `student_id`, `subject_id` | `credential_id_hmac` \| `device_id_hmac` |
| `qr.invalid_attempt` | `security_rejection` | `user` (`student`) | `rejected` | `QR_INVALID_TOKEN` \| `QR_FUTURE_TIMESTAMP` | `actor_id`, `student_id`, `subject_id`, `attendance_session_id` | `verification_method` |
| `qr.expired_attempt` | `security_rejection` | `user` (`student`) | `rejected` | `QR_EXPIRED` | `actor_id`, `student_id`, `subject_id`, `attendance_session_id` | `verification_method` |
| `qr.replayed_attempt` | `security_rejection` | `user` (`student`) | `rejected` | `QR_NONCE_REPLAY` | `actor_id`, `student_id`, `subject_id` | `nonce_hmac`, `verification_method` |
| `qr.unauthorized_attempt` | `security_rejection` | `user` (`student`\|`teacher`) | `rejected` | `QR_NOT_ENROLLED` \| `QR_COURSE_FORBIDDEN` \| `QR_ACTOR_MISMATCH` | `actor_id`, `student_id`, `subject_id` | `verification_method` |
| `face.verification_passed` | `verification_outcome` | `user` (`teacher`) \| `service` | `succeeded` | `FACE_MATCH_CONFIDENT` | `actor_id`, `student_id`, `subject_id`, `attendance_session_id` | `confidence_bucket` (`confident`) |
| `face.verification_rejected` | `security_rejection` | `user` (`teacher`) \| `service` | `rejected` | `FACE_MISMATCH` \| `FACE_UNCERTAIN` | `actor_id`, `student_id`, `subject_id`, `attendance_session_id` | `confidence_bucket` (`uncertain`\|`unknown`) |
| `liveness.verification_passed` | `verification_outcome` | `user` (`teacher`) \| `service` | `succeeded` | `LIVENESS_PASSED` | `actor_id`, `student_id`, `subject_id`, `attendance_session_id` | `liveness_passed: true` |
| `liveness.verification_rejected` | `security_rejection` | `user` (`teacher`) \| `service` | `rejected` | `LIVENESS_SPOOF_DETECTED` | `actor_id`, `student_id`, `subject_id`, `attendance_session_id` | `liveness_passed: false` |
| `ml.service_unavailable` | `technical_failure` | `service` | `failed` | `ML_UNAVAILABLE` \| `ML_API_KEY_MISSING` | `actor_id`, `subject_id`, `attendance_session_id` | `ml_endpoint`, `http_status` |
| `ml.inference_failed` | `technical_failure` | `service` | `failed` | `ML_INFERENCE_ERROR` | `actor_id`, `subject_id`, `attendance_session_id` | `ml_endpoint`, `http_status` |
| `ml.timeout` | `technical_failure` | `service` | `failed` | `ML_TIMEOUT` | `actor_id`, `subject_id`, `attendance_session_id` | `ml_endpoint`, `timeout_ms` |
| `ml.invalid_input` | `technical_failure` | `user` | `failed` | `ML_INVALID_IMAGE` \| `ML_NO_FACE` \| `ML_MULTIPLE_FACES` | `actor_id`, `subject_id`, `attendance_session_id` | `ml_endpoint` |
| `fallback.initiated` | `administrative_decision` | `user` (`teacher`\|`admin`) | `attempted` | `FALLBACK_INITIATED` | `actor_id`, `subject_id`, `attendance_session_id` | `fallback_method` |
| `fallback.accepted` | `administrative_decision` | `user` (`teacher`\|`admin`) | `succeeded` | `FALLBACK_ACCEPTED` | `actor_id`, `student_id`, `subject_id`, `attendance_id` | `fallback_method`, `action_note` |
| `fallback.rejected` | `security_rejection` | `user` (`teacher`\|`admin`) | `rejected` | `FALLBACK_REJECTED` | `actor_id`, `student_id`, `subject_id` | `fallback_method`, `action_note` |
| `fallback.manual_selected` | `administrative_decision` | `user` (`teacher`) | `fallback` | `MANUAL_VERIFICATION_SELECTED` | `actor_id`, `subject_id`, `attendance_session_id` | `fallback_method: "manual"` |
| `admin.security_approved` | `administrative_decision` | `user` (`admin`) | `succeeded` | `ADMIN_APPROVED` | `actor_id`, `student_id`, `subject_id`, `attendance_id` | `action_note` |
| `admin.security_rejected` | `security_rejection` | `user` (`admin`) | `rejected` | `ADMIN_REJECTED` | `actor_id`, `student_id`, `subject_id` | `action_note` |
| `admin.device_action` | `administrative_decision` | `user` (`admin`) | `succeeded`\|`failed` | `ADMIN_DEVICE_ACTION` | `actor_id`, `student_id` | `credential_id_hmac`, `action_note` |

---

## 4. Event Identity and Idempotency Contract

`[Proposed design]`

1. **Producer-Scoped Keys:** Producers construct deterministic keys formatted as `<source>:<event_type>:<operation_scope>` (e.g. `qr_service:qr.replayed_attempt:<nonce_hmac>:<student_id>`, `webauthn:device.revoked:<cred_hmac>:<recovery_token_hash>`, `attendance_mark:ml.timeout:<correlation_id>`). Separate producers cannot collide because `<source>` and `<event_type>` are part of the key.
2. **Unique Partial Index:** `create_index([("idempotency_key", ASCENDING)], unique=True, partialFilterExpression={"idempotency_key": {"$type": "string"}})`. Events without an `idempotency_key` (`None` / omitted) are excluded by the `$type: "string"` partial filter and never collide with each other.
3. **Conflict Detection on `DuplicateKeyError`:** When `insert_one` raises `DuplicateKeyError`:
   - Fetch the existing document by `{"idempotency_key": key}`.
   - Compare normalized semantic identity: `(event_type, source, actor_id, student_id, subject_id, reason_code, outcome_status, schema_version)`.
   - **Identical match:** Return existing `event_id` as an idempotent replay (no duplicate row).
   - **Mismatch:** Raise `SecurityAuditConflictError` (logged as an integrity conflict, never silently treated as success).
4. **Examples:**
   - *Normal insert:* `idempotency_key="qr_service:qr.expired_attempt:abc123:stu1"` → inserted once with UUID `event_id`.
   - *Repeated identical retry:* Same key & payload → `DuplicateKeyError` → identity matches → returns existing `event_id`.
   - *Conflicting reuse:* Same key `"qr_service:qr.expired_attempt:abc123:stu1"` reused with `event_type="qr.replayed_attempt"` → `DuplicateKeyError` → identity mismatch → raises `SecurityAuditConflictError`.
   - *Cross-producer isolation:* `webauthn:device.revoked:h1` vs `admin:admin.device_action:h1` → distinct keys, both persist cleanly.

---

## 5. Persistence Architecture

`[Proposed design]`

- Dedicated collection `attendance_security_events` managed solely by `app/services/security_audit.py` (`record_security_event()`, `query_security_events()`).
- **Append-Oriented vs. Immutable:** Application code exposes no `update` or `delete` methods. However, MongoDB `insert_one` at the application layer **does not provide cryptographic immutability** or prevent a privileged database administrator from altering documents directly.

---

## 6. Transaction and Failure Semantics

`[Proposed design]` `[Maintainer approval required]`

| Event Category / Operation | Persistence Requirement | Application Behavior on Audit DB Failure | Recovery / Integrity Guarantee |
|---|---|---|---|
| **Device revocation** (`device.revoked`) | **Transactional when on replica set** (`db.client.start_session()` + `with_transaction` updating `attendance_device_credentials` + inserting `attendance_security_events`) | **Never leave a compromised device active:** if transaction fails, device state is not falsely reported revoked; if non-transactional fallback is ever used, revoke device first and emit high-severity structured fallback log if audit insert fails | Prevents recording a revocation when device update failed, and prevents audit outage from keeping a revoked device trusted |
| **Fallback acceptance** (`fallback.accepted`) | **Synchronous / transactional with mark** (must persist audit event before/with accepting reduced-strength verification) | **Fail closed (`503`):** reject fallback acceptance if required audit event cannot be durably recorded | Prevents un-audited bypass of primary biometric/QR verification |
| **Admin security actions** (`admin.*`) | **Atomic state + event** when mutating DB state; `outcome_status="attempted"` vs `"succeeded"` vs `"failed"` | **Fail closed (`503`)** on state-mutating admin actions if audit persistence fails; failed actions record `outcome_status="failed"` if audit is reachable | Never records `succeeded` for a failed operation |
| **Security rejections** (`qr.*`, `device.*_attempt`, `liveness.verification_rejected`, `face.verification_rejected`) | **Best-effort synchronous** before raising `401`/`403`/`409` | Log structured fallback error; **still enforce the security rejection** (`401`/`403`/`409`) | Audit outage never lets a rejected attempt succeed |
| **ML technical failures & ordinary verification outcomes** (`ml.*`, `face.verification_passed`, `liveness.verification_passed`) | **Non-blocking / best-effort** | Log structured fallback error; **do not block** attendance or classify ML outages as fraud | Preserves availability and avoids false fraud attribution |

---

## 7. Privacy and Redaction Policy

`[Proposed design]` `[Maintainer approval required]`

- **Strictly Excluded:** Raw QR JWTs/nonces, WebAuthn private keys/raw registration/authentication payloads, raw images/base64 frames, facial embeddings, passwords, session JWTs, cookies, raw GPS coordinates, and unfiltered exception tracebacks.
- **Metadata Field Privacy Audit:**
  - `credential_id_hmac` / `device_id_hmac` / `nonce_hmac`: **Keyed HMAC-SHA256** (using server-side `SECURITY_AUDIT_HMAC_KEY`, falling back to derived key only if explicitly configured) is preferred over plain SHA-256 so identifiers cannot be dictionary-correlated offline, while remaining linkable within audit investigations.
  - `distance_meters`: **Omit raw float** or bucket (`within_radius` / `outside_radius`) rather than storing exact distance that leaks location proximity.
  - `liveness_passed` (`bool`): Necessary to distinguish spoof rejections from technical errors; non-identifying.
  - `confidence_bucket` (`confident` | `uncertain` | `unknown`): Bucketed enum instead of exact float distance score.
  - `ml_endpoint`: Fixed allowlisted route identifier (`encode-face`, `detect-faces`, `batch-match`), never full URLs or query strings.
  - `http_status`, `timeout_ms`: Safe integer diagnostics for technical ML failures; non-identifying.
  - `action_note`: Sanitized short text (max 200 chars, stripped of newlines/tokens).
- Any metadata key outside the Pydantic allowlist is rejected/dropped at validation time.

---

## 8. Access-Control Model

`[Proposed design]` `[Maintainer approval required]`

- **Internal Write Authorization:** Only backend service modules call `record_security_event()`. No public or student-facing write endpoint exists.
- **Conservative Initial Read Policy:** **`admin`-only** (`role == "admin"`).
  - Because no `institution_id` tenancy exists yet `[Verified existing behavior]`, `admin` queries are global across the single deployment.
  - `student` and `parent` roles receive `403 Forbidden` on raw security-event queries (students continue using `GET /api/webauthn/device/status` for their own device history).
  - **Teacher Access (`[Deferred implementation decision]`):** Do not enable teacher reads initially. Enabling teacher reads later would require verifying `subject_id` ownership (`professor_ids`/`teacher_id`), filtering out non-subject device/admin events, and redacting cross-subject student data.

---

## 9. Device Audit Integration Recommendation

`[Proposed design]` `[Maintainer approval required]`

- **Option Comparison:**
  - *Option A (Keep `attendance_device_audit` + controlled bridge):* `attendance_device_service.py` keeps writing `attendance_device_audit` (preserving `get_status()`'s `history` contract and existing #638 tests zero-risk) and calls a thin bridge/hook to emit into `attendance_security_events` (ideally inside the same MongoDB transaction when `session` is passed).
  - *Option B (Make `attendance_security_events` sole source immediately):* Breaks or requires rewriting `get_status()` and existing #638 tests, increasing merge conflict risk.
  - *Option C (Temporary dual-write without clear owner):* Risks drift without a defined reconciliation path.
- **Recommendation:** **Option A (Controlled Bridge)** initially, keeping `attendance_device_audit` for `GET /webauthn/device/status` compatibility while emitting canonical `device.*` events to `attendance_security_events` with deterministic `idempotency_key`s. Revisit retiring `attendance_device_audit` only after maintainers approve.

---

## 10. Retention Proposal (Unapproved)

`[Maintainer approval required]` `[Deferred implementation decision]`

- **No TTL index or automatic deletion is approved or implemented in Stage 2** unless maintainers explicitly approve one.
- **Proposal:** `180`-day active retention window is proposed as a starting discussion baseline. Automatic TTL deletion (`expireAfterSeconds`) would permanently remove forensic evidence needed for semester-long attendance disputes; an explicit archival/export job or admin-triggered purge is safer than silent TTL deletion.
- Append-oriented writes during retention do not equate to permanent immutability.

---

## 11. Index Proposal (`attendance_security_events`)

`[Proposed design]` `[Maintainer approval required]` — *No indexes created in Stage 1.*

1. `event_id` (`ASCENDING`, `unique=True`) — external ID lookup.
2. `idempotency_key` (`ASCENDING`, `unique=True`, `partialFilterExpression={"idempotency_key": {"$type": "string"}}`) — collision-safe deduplication without indexing `None`.
3. `occurred_at` (`DESCENDING`) — chronological admin audit queries.
4. `(event_type, occurred_at DESC)` — filtering by event type.
5. `(student_id, occurred_at DESC)` (`partialFilterExpression={"student_id": {"$exists": True, "$ne": None}}`) — student investigation queries.
6. `(actor_id, occurred_at DESC)` (`partialFilterExpression={"actor_id": {"$exists": True, "$ne": None}}`) — actor audit queries.
7. `(attendance_session_id, occurred_at DESC)` (`partialFilterExpression={"attendance_session_id": {"$type": "string"}}`) — live-session incident correlation.
8. `(correlation_id)` (`partialFilterExpression={"correlation_id": {"$type": "string"}}`) — cross-service tracing.
*(No TTL index and no `institution_id` index until multi-tenancy exists.)*

---

## 12. Correlation Propagation

`[Proposed design]`

- **HTTP:** Validate incoming `X-Correlation-ID` in `CorrelationIdMiddleware` (`^[A-Za-z0-9._-]{1,64}$`); if missing or invalid, generate a fresh UUIDv4 so untrusted clients cannot inject arbitrary log/DB payloads.
- **ML-Service Calls:** Update `MLClient._make_request()` to read `correlation_id` from `structlog.contextvars.get_contextvars()` and forward it as `X-Correlation-ID` (in Stage 2).
- **Socket.IO & Background Tasks:** Generate a per-event/per-task UUIDv4 `correlation_id` when not inside an HTTP request context (e.g., `attendance_socket_service.py` handlers, `flush_attendance_data()`, `scheduler.py`), and pass it explicitly into `record_security_event()`.
- **Retries:** Preserve the originating `correlation_id` and `idempotency_key` across retries so retried writes deduplicate cleanly.

---

## 13. Complete Test Matrix

`[Proposed design]`

- **Schema & Validation:** Valid event; missing required fields; invalid `event_type`/`category`/`outcome_status`/`actor_type`; naive vs UTC timestamps; rejection of non-allowlisted metadata keys; sanitization of `action_note`.
- **Idempotency & Persistence:** Normal insertion; identical replay returns existing `event_id`; conflicting reuse with same `idempotency_key` raises `SecurityAuditConflictError`; cross-producer isolation; `idempotency_key=None` allows multiple distinct events; append-only service API has no update/delete methods.
- **Transaction & Failure Policy:** MongoDB `rs0` transaction rollback on `device.revoked` / `fallback.accepted` failure; device revocation still revokes device even if audit fallback triggers; `fallback.accepted` fails closed (`503`) on audit failure; failed admin action records `outcome_status="failed"` rather than `succeeded`; ML failure records `category="technical_failure"` (never `security_rejection`) and does not block flow.
- **Correlation & Privacy:** Validated `X-Correlation-ID` propagation in HTTP, ML calls, Socket.IO, and background tasks; untrusted `X-Correlation-ID` replaced; assertions that raw QR JWTs/nonces, WebAuthn keys, images/frames, embeddings, and raw GPS coordinates never appear in stored documents.
- **Authorization & Compatibility:** `admin` read succeeds; `teacher`, `student`, `parent` reads return `403`; existing `attendance_device_audit` / `GET /webauthn/device/status` behavior remains intact.

---

## 14. Related-Issue Integration Boundaries

- **#592 (Merged):** Reuse `db.attendance._id` (`attendance_id`), `subject_id`, `student_id`, and `record_marks()` without modifying canonical attendance semantics.
- **#638 (Merged):** Bridge `attendance_device_service.py` (`attendance_device_audit`) rather than rewriting or duplicating WebAuthn exclusivity logic.
- **#597 (Open — Signed QR):** Do not modify `qr_service.py` token/nonce contracts independently; add `qr.*` producer hooks only after #597 and this schema are aligned.
- **#663 (Open — PR #665):** Avoid editing `attendance_socket_service.py` close paths until #663 lands or is coordinated.

---

## 15. Implementation Sequence (Proposed — Do Not Execute Yet)

1. `app/schemas/security_audit.py` — Pydantic event schema, enums, and strict metadata allowlist.
2. `app/services/security_audit.py` + `app/db/indexes.py` — append-oriented `record_security_event()`, conflict-checked `idempotency_key`, `query_security_events()`, and indexes.
3. `app/api/routes/security_audit.py` (admin-only `GET /api/security/events`) + `CorrelationIdMiddleware` / `MLClient` correlation propagation.
4. Producer integration: WebAuthn/device (`#638` bridge) → QR (`#597` coordinated) → Face/Liveness/ML/Fallback (`attendance.py`) → Admin actions.
5. Unit, integration (`rs0`), privacy, and E2E tests + docs.

---

## 16. Explicit Maintainer Decisions Required Before Stage 2

1. **Event Schema & Taxonomy:** Approve `attendance_security_events` schema, `actor_type`/`actor_role`/`attendance_session_id` separation, and the 24-event taxonomy.
2. **Device Audit Integration (#638):** Approve Option A (keep `attendance_device_audit` for `/webauthn/device/status` compatibility + bridge `device.*` events into `attendance_security_events`).
3. **Retention & TTL Policy:** Approve keeping TTL disabled initially (no automatic deletion) and confirm target retention policy (e.g., `180`-day proposal via future archival/purge).
4. **Audit Read Access Control:** Confirm `admin`-only reads initially (with `student`/`parent` denied and teacher access deferred).
5. **Critical Event Failure Policy:** Confirm fail-closed (`503`) for `fallback.accepted` & state-mutating `admin.*`, transactional/non-blocking-revocation handling for `device.revoked`, and non-blocking `technical_failure` logging for `ml.*`.
6. **Producer Integration Boundaries (#597 / #663):** Confirm sequencing with open signed-QR (#597) and session-closing (#663) PRs.

---

## 17. Implemented Operations, Access Control, Retention & Investigation Guide

### Producer Coverage
- **Device & WebAuthn (`app/services/attendance_device_service.py`, `app/api/routes/webauthn.py`, `app/core/scheduler.py`)**: `device.registered`, `device.replaced`, `device.revoked`, `device.unauthorized_attempt`, `device.unregistered_attempt`, plus periodic outbox reconciliation with capped backoff, quarantine, and idempotent manual replay.
- **Signed QR (`app/services/qr_service.py`, `app/api/routes/qr.py`)**: `qr.invalid_attempt` (`QR_INVALID_TOKEN`, `QR_FUTURE_TIMESTAMP`), `qr.expired_attempt` (`QR_EXPIRED`), `qr.replayed_attempt` (`QR_NONCE_REPLAY`), `qr.unauthorized_attempt` (`QR_COURSE_FORBIDDEN`, `QR_NOT_ENROLLED`, `QR_ACTOR_MISMATCH`).
- **Face & Liveness (`app/api/routes/attendance.py`, `app/services/attendance_socket_service.py`, `app/services/security_audit.py`)**: `liveness.verification_rejected` (`LIVENESS_SPOOF_DETECTED`), `face.verification_rejected` (`FACE_MISMATCH`).
- **ML Technical Failures (`app/services/ml_client.py`)**: `ml.service_unavailable` (`ML_UNAVAILABLE`, `ML_API_KEY_MISSING`), `ml.timeout` (`ML_TIMEOUT`), `ml.inference_failed` (`ML_INFERENCE_ERROR`). Always categorized as `technical_failure`, never `security_rejection` or fraud.
- **Technical Fallback (`app/services/attendance_socket_service.py`, `app/services/qr_service.py`)**: `fallback.initiated` (`FALLBACK_INITIATED`), `fallback.rejected` (`FALLBACK_REJECTED`), `fallback.accepted` (`FALLBACK_ACCEPTED`). Initiated and accepted fallback events are recorded as `administrative_decision` (never fraud).
- **Admin Review Endpoints**: Dedicated admin query/decision endpoints (`admin.*`) are scoped to #643.

### Access Restrictions, Retention & Redaction
- **Write Access**: Only internal backend services call `append_security_event(db, payload)` (append-only; no public write/update/delete routes).
- **Read Access**: Direct database/operational access only in Issue #642; admin query APIs are scoped to #643.
- **Retention**: `idx_sec_recorded_at_ttl` (`app/db/indexes.py`) enforces a `180`-day TTL (`15,552,000` seconds) on `recorded_at`.
- **Redaction & HMAC Rules**: `SecurityEventMetadata` (`extra="forbid"`) rejects arbitrary keys. Raw QR tokens, nonces, WebAuthn keys/credentials, raw biometric frames, embeddings, and HMAC secrets are never persisted or logged. Credential IDs and QR nonces are pseudonymized with `hmac_digest(...)`; idempotency keys use `SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY`.

### Technical Fallback Semantics & Safe Investigation
- **Technical Failures vs. Fraud**: ML outages, timeouts, 5xx inference errors, and session-level `qr_fallback` openings describe technical/equipment conditions and must never be counted as spoof/fraud signals.
- **Safe Investigation**: Query `attendance_security_events` by `correlation_id`, `actor_id`, `subject_id`, `attendance_session_id`, or `event_type` + `recorded_at` range. Correlate across `backend-api` and `ml-service` logs using `correlation_id` without exposing HMAC keys or raw client payloads.
