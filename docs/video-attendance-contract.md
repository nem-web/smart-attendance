# Session-Scoped Video Processing API & ML Contract

> **Status:** Foundation Contract for `nem-web/smart-attendance#645` (blocks `#646` UI capture and `#647` reviewed persistence).
> **Base API Prefix:** `/api/attendance` (all backend routers in `server/backend-api/app/main.py` mount under `/api`).

---

## 1. Scope & Non-Goals

This contract defines the session-scoped, bounded, teacher-authenticated HTTP API for processing sampled webcam frames during an active attendance session and returning structured candidate evidence.

- **In scope:**
  - Server-side creation, authorization, and closing of `attendance_sessions` metadata records.
  - Validation of sampled JPEG/PNG frames (size, frame count, duration, magic bytes, dimensions, EXIF stripping).
  - Bounded ML orchestration (`detect_faces` + `batch_match`) with explicit separation between technical failures (`timeout`, `ml_unavailable`, `partial`) and identity/liveness outcomes (`verified`, `low_confidence`, `mismatch`, `liveness_failed`, `not_seen`).
  - Privacy-safe logging and strict zero-retention defaults.
- **Out of scope (covered by `#646` / `#647` / `#636`):**
  - Writing or mutating attendance records (`db.attendance`, `db.attendance_daily`, `db.subjects`, `record_marks`) — **`attendance_written` is ALWAYS `false`**.
  - Frontend camera UX (`#646`) and teacher review/persistence workflow (`#647`).
  - QR token contract, WebAuthn device binding, and biometric enrollment.

---

## 2. Authentication, Authorization & Session Isolation

All endpoints require a valid Teacher Bearer JWT validated by `get_current_teacher` (`app/api/deps.py`):

- **Role check:** Only `role == "teacher"` with a valid single-device `session_id` (if present in token) and an existing teacher profile is permitted (`401` if unauthenticated/invalid/conflicting session, `403` if non-teacher).
- **Resource & tenant ownership:**
  - `POST /api/attendance/sessions` verifies `subject_id` exists (`404` if missing) and the authenticated teacher is listed in `subject.professor_ids` or `subject.teacher_id` (`403` otherwise).
  - `POST /api/attendance/sessions/{session_id}/close` and `POST /api/attendance/sessions/{session_id}/video-frames` verify the session exists (`404` if missing) and is owned by the authenticated teacher (`403` otherwise).
- **Server-side state & course binding:**
  - Closed (`status == "closed"`) or expired (`expires_at <= now`) sessions are rejected with `409 Conflict`.
  - Submitting a `subject_id` that does not match `session.subject_id` is rejected with `409 Conflict`.

---

## 3. Endpoints

### 3.1 `POST /api/attendance/sessions`

Creates an active server-side video attendance session bound to a single subject and teacher.

- **Rate limit:** `RATE_LIMIT_ATTENDANCE_MARK` (`30/minute` per teacher).
- **Request JSON (`extra="forbid"`):**
  ```json
  {
    "subject_id": "65f1a2b3c4d5e6f7a8b9c0d1",
    "ttl_minutes": 180
  }
  ```
  - `subject_id`: required 24-hex ObjectId string.
  - `ttl_minutes`: optional integer (`5 <= ttl_minutes <= 240`, defaults to `VIDEO_SESSION_TTL_MINUTES = 180`).
- **Response (`201 Created`):**
  ```json
  {
    "session_id": "vid_...",
    "subject_id": "65f1a2b3c4d5e6f7a8b9c0d1",
    "status": "active",
    "created_at": "2027-01-02T09:00:00+00:00",
    "expires_at": "2027-01-02T12:00:00+00:00",
    "closed_at": null,
    "limits": {
      "max_frames_per_request": 5,
      "max_frame_bytes": 2097152,
      "max_total_bytes": 8388608,
      "max_duration_ms": 15000,
      "processing_timeout_seconds": 15.0,
      "allowed_mime_types": ["image/jpeg", "image/png"],
      "recommended_sample_fps": 1.5
    }
  }
  ```

### 3.2 `POST /api/attendance/sessions/{session_id}/close`

Closes an active session owned by the teacher so subsequent frame submissions are rejected (`409`). Idempotent if already closed by the same owner.

- **Response (`200 OK`):** `VideoSessionResponse` with `status: "closed"` and `closed_at` timestamp.

### 3.3 `POST /api/attendance/sessions/{session_id}/video-frames`

Validates and processes a bounded batch of sampled frames against enrolled verified students of the session's subject. **Never writes attendance records.**

- **Rate limit:** `RATE_LIMIT_VIDEO_PROCESS` (`12/minute` per teacher via `get_teacher_rate_limit_key`, returning `429` with `Retry-After`).
- **Request JSON (`extra="forbid"`):**
  ```json
  {
    "subject_id": "65f1a2b3c4d5e6f7a8b9c0d1",
    "duration_ms": 3000,
    "frames": [
      {
        "image_base64": "data:image/jpeg;base64,/9j/4AAQ...",
        "captured_at_ms": 0,
        "frame_index": 0
      }
    ]
  }
  ```

---

## 4. Supported Input, Sampling & Hard Limits

| Limit / Parameter | Default / Config Env | Value | Rejection Status |
|---|---|---|---|
| Allowed formats | Hardcoded | `image/jpeg`, `image/png` (magic-byte + Pillow verified; no raw video files, no WebP/SVG) | `400 Bad Request` |
| Image dimensions | `FileSecurityValidator` | `10x10` min, `4096x4096` max | `400 Bad Request` |
| Max frames per request | `VIDEO_MAX_FRAMES_PER_REQUEST` | `5` (`1..5` frames; recommended ~1–2 FPS sampling) | `422 Unprocessable Entity` |
| Max capture window (`duration_ms`) | `VIDEO_MAX_DURATION_MS` | `15000` ms (`0..15000`) | `422 Unprocessable Entity` |
| Max decoded bytes per frame | `VIDEO_MAX_FRAME_BYTES` | `2 MiB` (`2,097,152` bytes) | `413 Content Too Large` |
| Max total decoded bytes per request | `VIDEO_MAX_TOTAL_BYTES` | `8 MiB` (`8,388,608` bytes) | `413 Content Too Large` |
| Pre-parse `Content-Length` guard | `VIDEO_MAX_TOTAL_BYTES * 2` | `16 MiB` (`16,777,216` bytes) | `413 Content Too Large` |
| Request processing budget | `VIDEO_PROCESSING_TIMEOUT_SECONDS` | `15.0` s total monotonic deadline | `504` (0 frames) / `200 partial` |
| Per-teacher rate limit | `RATE_LIMIT_VIDEO_PROCESS` | `12/minute` | `429 Too Many Requests` + `Retry-After` |
| Unknown JSON fields | Pydantic `extra="forbid"` | Disallowed on all request models | `422 Unprocessable Entity` |

---

## 5. Confidence, Liveness & Technical Status Schema

### 5.1 Per-Student Outcome Rules (`StudentVideoResult.outcome`)

Threshold constants come from `app/core/config.py` (`ML_CONFIDENT_THRESHOLD = 0.50`, `ML_UNCERTAIN_THRESHOLD = 0.60`), where `distance = 1 - cosine_similarity` (lower distance = stronger match).

| Outcome | Condition | `review_required` |
|---|---|---|
| `verified` | At least one live frame (`is_live is True`) with `distance < ML_CONFIDENT_THRESHOLD` (`0.50`) and no conflicting spoofed (`is_live is False`) match for that student in the batch | `false` |
| `low_confidence` | Best match has `ML_CONFIDENT_THRESHOLD <= distance < ML_UNCERTAIN_THRESHOLD`, OR `is_live is None` (uncertain liveness), OR conflicting `verified` and `liveness_failed` signals in the same batch | `true` |
| `liveness_failed` | Student was matched only on spoofed observation(s) (`is_live is False`) | `true` |
| `mismatch` | Closest candidate match had `distance >= ML_UNCERTAIN_THRESHOLD` (`0.60`) | `true` |
| `not_seen` | Enrolled verified student was not observed in any processed frame | `false` |

Unmatched faces (`student_id is None` or `distance >= ML_UNCERTAIN_THRESHOLD`) also increment `mismatch_count` in per-frame and batch summary metrics.

### 5.2 Technical Status vs. Identity Outcomes (`VideoFramesProcessResponse`)

| `technical_status` | `error_class` | HTTP Status | Meaning |
|---|---|---|---|
| `"ok"` | `null` | `200` | All submitted frames were processed by ML |
| `"partial"` | `"timeout"` \| `"ml_unavailable"` | `200` | `>= 1` frames succeeded before a later frame timed out or ML became unavailable |
| `"timeout"` | `"timeout"` | `504` | Zero frames succeeded due to ML timeout / request deadline exceeded |
| `"ml_unavailable"` | `"ml_unavailable"` | `503` | Zero frames succeeded due to ML connection/5xx/missing API key |

In **all** outcomes (including `ok`, `partial`, `timeout`, and `ml_unavailable`):
- `attendance_written` is **`false`**.
- Neither `record_marks` nor `db.attendance` / `db.attendance_daily` / `db.subjects` is mutated.
- A technical failure is **never** treated as attendance or student fraud.

---

## 6. Privacy & No-Retention Policy

- **In-memory processing only:** Frames are decoded in memory, validated via magic bytes and Pillow, stripped of EXIF metadata via `FileSecurityValidator.strip_metadata` before forwarding to ML, and immediately dereferenced/deleted in a `finally` block.
- **No media or biometric persistence:** `attendance_sessions` stores only session metadata (`session_id`, `subject_id`, `teacher_id`, `status`, `created_at`, `expires_at`, `closed_at`) with a MongoDB TTL index (`expireAfterSeconds=0` on `expires_at`). Raw frames, base64 strings, and face embeddings are never stored in `attendance_sessions`, HTTP responses, or logs.
- **Privacy-safe logging:** Structured logs emit only non-biometric metadata (`session_id`, `subject_id`, `teacher_id`, `frames_submitted`, `frames_processed`, `frames_failed`, `technical_status`, `error_class`, `processing_time_ms`).
- **Retention change gate:** Retaining raw video or frames in the future requires a separate maintainer-approved retention, consent, and encryption policy before any storage implementation is added.
