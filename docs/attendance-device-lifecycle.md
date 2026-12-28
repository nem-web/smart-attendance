# Exclusive attendance-device lifecycle (#638)

## What this proves — and what it does not

A student has **one active WebAuthn credential** for QR attendance, and a
credential can belong to **only one student**. Registration requires an
authenticated, email-verified student account and WebAuthn user
verification (biometric/PIN, `userVerification: "required"`, platform
authenticator).

This is exclusive **credential** ownership, not hardware binding:

- Passkeys may be **synced** across a student's devices through their
  platform account (e.g. iCloud Keychain / Google Password Manager), so
  the same credential can legitimately appear on more than one physical
  device. We do not claim it proves possession of one specific phone.
- User verification proves someone unlocked the authenticator locally;
  it does not prove the account owner's identity beyond that unlock.
- Attestation is not used to identify device models, and no raw private
  keys, reusable secrets, or unnecessary PII are stored. Only the
  credential id, public key, sign count, status, and a SHA-256 hash of
  the credential id are kept; APIs/audit logs expose only a short
  fingerprint of that hash.

QR-only enforcement that consumes this lifecycle is tracked separately
(#639); face attendance and general account access are unchanged.

## Data model

`attendance_device_credentials` is the registry/source of truth (the
legacy embedded `users.webauthn_credentials` array cannot carry the
needed unique indexes; status is mirrored back into it so revoked
credentials are rejected by the authentication path):

| Field | Notes |
|---|---|
| `user_id`, `credential_id`, `public_key`, `sign_count` | as before |
| `credential_id_hash` | SHA-256 of credential id, **unique** |
| `status` | `pending` \| `active` \| `revoked` |
| `created_at`, `activated_at`, `revoked_at`, `revoke_reason` | lifecycle |

Indexes (created at startup in `app/db/indexes.py`): unique
`credential_id_hash`; partial unique `user_id` where `status="active"`;
partial unique `user_id` where `status="pending"`. These are the
concurrency guard — concurrent enrollments cannot both become active,
and a credential already owned by another student (even revoked)
cannot be claimed by a second student.

`attendance_device_audit` records `enrolled`, `replaced`, `revoked`, and
`legacy_adopted` events with only the credential hash, reason, and
timestamp.

## API

All endpoints require authentication. Credential material is never
returned after registration.

- `GET /webauthn/device/status` → `{has_active_device, status,
  credential_fingerprint, enrolled_at, has_legacy_trusted_device,
  migration_required, history[]}`
- `POST /webauthn/register/options` `{replacement?: boolean}` → `409`
  (`attendance_device_already_active`) if a device is active and this is
  not a replacement; `403` for unverified students.
- `POST /webauthn/register/verify` `{credential, recovery_otp?}`
  (legacy bare-credential body still accepted) → `{status, device}`.
  Replacement without a valid recovery code → `409`.
- `POST /webauthn/device/recovery-otp` → emails a 6-digit code
  (10-minute expiry, 5 attempts, stored hashed, single-use) authorizing
  replacement or revocation.
- `POST /webauthn/device/revoke` `{recovery_otp}` → revokes the active
  credential (auditable; record retained as `revoked`).
- `POST /webauthn/authenticate/options|verify` only offer/accept the
  active credential; revoked credentials are rejected with `403`.

Replacement is staged as `pending`, the previous credential is revoked,
and only then is the replacement activated, so there is never a moment
with two active credentials. A rejected registration is rolled back out
of the embedded array so it can never authenticate.

## Migration from `trusted_device_id`

Non-destructive: `trusted_device_id` is never deleted and old records
remain readable. `status.migration_required` is true when a legacy
trusted device exists but no active credential does, prompting
enrollment. Pre-lifecycle embedded WebAuthn credentials are adopted
into the registry on first status/enrollment check (first becomes
active, extras revoked, nothing deleted). On enrollment,
`attendance_credential_hash` and `attendance_device_migrated_at` are set
on the user document.
