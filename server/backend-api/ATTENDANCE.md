# Attendance consistency

## Which record to trust

Each enrolled user's mark for a subject and school calendar day lives in
`attendance`. The daily API reserves period zero. Its deterministic ID is
`day:<subject ObjectId>:<user ObjectId>:<YYYY-MM-DD>`. The class and subject
fields carry the same subject ID for compatibility with the existing index.
The student ID refers to users._id, the ID stored in the subject roster.
Do not merge distinct legacy periods or assume several timetable periods are
represented by this API. A multi-period UI would need a separate identity contract.

The school's timezone defaults to Asia/Kolkata. A timestamp with an offset is
converted before date validation. A date without an offset denotes the local
calendar date. A missing confirmation date defaults to today's school date.
Buffered live scans keep the server's school date at receipt across midnight.

## Write and read paths

- Teachers confirm manual and reviewed face results through /attendance/confirm.
  Detection alone creates no mark. The last committed teacher confirmation
  wins. Repeating the same confirmation leaves counts unchanged. A delayed
  offline confirmation with different content is a correction, so stale
  clients should refresh before resubmitting.
- QR, signed QR, buffered scans and confirmations call record_marks. Scans
  never replace an existing mark. Direct duplicates return 409. Buffered
  retries skip known marks. A QR location flag is recorded for review and does
  not change a valid check-in to absent.
  Unsubmitted students stay unmarked. Live session confirmation can explicitly
  submit absences.
- A MongoDB replica set is required. A subject revision write serializes
  competing transactions. Mark changes, enrolled student counters, audit
  events, signed receipts and the day summary commit together. The counter
  delta subtracts the old status and adds the new one. The daily summary
  counts explicit marks. Authentication and signed-token nonce consumption
  precede the transaction. A failed scan may require a fresh QR.
- The profile and dashboard use the same roster counters. The forecast uses
  the profile counts for its simulation. Full reports and subject analytics
  use the counters. Date-filtered reports and weekly student trends use
  durable marks. Dashboard time windows use attendance_daily. A seven-day
  audit log cannot establish attendance. It can expire without changing totals.
- This design preserves existing lifetime totals where historical details
  are missing. Date-filtered reads require reconciled daily marks. Complete
  the checks below before enabling the new readers on historical data.

## Signed QR check-ins

After the teacher joins a live Socket.IO room, send its session ID, subject
and acknowledged generation to GET `/api/qr/generate` as `session_id`,
`course_id` and `generation`. Display the returned `qr_token` unchanged for
at most `expires_in_seconds`. Closing or reusing a room invalidates its codes.
The student sends `qr_token`, `location` (lat and lng), and the registered
device's `webauthn_credential` to POST `/api/attendance/qr-mark`. The access
token identifies the student. A classroom shares a rotating code, but nonce
consumption is per student. The daily ledger also prevents a second mark with
a different code. Only committed scans trigger a live notification.

Deploy the frontend and API together. Unsigned JSON codes and the old
`student_scan` socket event no longer mark attendance. The compatibility
`/api/attendance/mark-qr` endpoint requires a signed token with matching
subject and session. Live rooms are process-local. Run one API worker per
deployment until room state, locking and event delivery are shared across
workers. The ML service has no such restriction.

## QR fallback for face sessions

A live room has a mode, fixed when `join_session` creates it. The default,
`qr`, is ordinary QR attendance and does not depend on the ML service. A `face`
room refuses to issue or accept QR codes until its teacher allows the fallback
and then opens it for a technical failure. Only the room's own teacher can send
these Socket.IO events, and both need the room's current `generation`:

| Event | Data | Answer |
| --- | --- | --- |
| `set_qr_fallback` | `sessionId`, `generation`, `enabled` | `ok`, `enabled` |
| `open_qr_fallback` | `sessionId`, `generation`, `reason` | `ok`, `reason`, `source` |

Disabling the fallback closes it at once, including for a code on display.

| Reason | Meaning | Accepted when |
| --- | --- | --- |
| `ml_timeout` | The ML service did not answer in time | The server saw it |
| `ml_unavailable` | The ML service is down, starting or not configured | The server saw it |
| `ml_error` | The ML service answered with an error | The server saw it |
| `camera_unavailable` | The teacher's camera cannot be used | The teacher's page reports it |
| `network_interruption` | The teacher's page lost its connection | The teacher's page reports it |

The page joins the `face` room as soon as a class is chosen, so the review
counts below cover the whole session, not only the time after the fallback was
allowed. A room with no policy and no such results is dropped on disconnect.

The server sees ML failures while it processes frames. If it has seen none, it
checks the service's readiness when the teacher opens the fallback. It refuses
a reason from the teacher's page within five seconds of a processed frame. An
unrecognised face or a failed liveness check is a result, not a failure, and
never opens the fallback.

A fallback check-in needs the same signed code and registered device as any
other. Its `attendance.method` and receipt `method` are `qr_fallback`. The
receipt in `qr_attendance` also has a `fallback` object with the reason, its
source (`server` or `teacher`), and how many failed liveness checks and
unrecognised faces the session had. Those counts cover the whole session. They
are for review and do not describe the student who scanned. The reason never
affects `proxy_suspected`. A later teacher confirmation can replace
`attendance.method`, so use the receipt as the lasting record.

## Staged migration and rollback

1. Pause writes for the subject. Save a consistent snapshot of subjects,
   attendance, attendance_daily, qr_attendance and attendance_logs. Record
   the base revision and retain the old application build. Restore the
   snapshot to an isolated replica set and check restoration first.
2. From server/backend-api, set MONGO_URI and MONGO_DB_NAME explicitly for
   the isolated database. Start with a read-only run and preserve its JSON.

   ```bash
   python -m scripts.reconcile_attendance --subject "$SUBJECT_ID"
   ```

3. Review existing marks, candidate count, legacy replacements, missing day
   summaries, refused counter repairs, and conflicts. The tool accepts explicit
   legacy `attendanceRecords`, `attendance_daily.marked`, unexpired
   `attendance_logs`, and legacy `period=0` `attendance` rows only when user
   and date are known and sources agree. Existing durable marks take
   precedence, and `period > 0` records are never collapsed or deleted.
   Mixed periods, missing history, unpaired signed receipts, and inconsistent
   totals require review. Exit 2 means the subject was skipped. Expired logs
   and aggregate counters alone cannot recover individual marks. Because the
   current schema has no independent completeness boundary or enrollment-start
   snapshot proving full lifetime coverage, `--repair-counters` conservatively
   refuses to overwrite mismatched stored counters and reports a conflict for
   teacher verification.
   Resolve discrepancies with the responsible teacher and recheck before rollout.
4. On a clean staging copy, run the same command with `--apply`. It validates
   again inside the transaction, inserts missing marks and missing summaries,
   and preserves existing history. Repeat the dry run. Expect zero candidates,
   missing summaries and conflicts. Compare counts, corrections, percentages,
   date-filtered CSV and profile against the verified source for two dates.
5. Roll out in a maintenance window only after review. Do not mix versions
   of the writers. If verification fails, keep writes paused, roll back the
   application, restore the consistent pre-batch snapshot for the affected
   subject, and compare with the original counts before resuming. If users
   have already submitted later marks, preserve and reconcile those separately
   before restoring anything. Never delete an entire collection to undo a batch.

## Tests

Run pytest from server/backend-api using a dedicated disposable MongoDB replica
set. The integration fixtures drop their test database. Include the consistency,
school time, report, teacher authorization and signed QR atomicity tests.
Face recognition in the integration test uses synthetic detections. Run the
frontend tests and production build from frontend. Live devices, a deployed
ML service and a production migration require separate staging verification.
