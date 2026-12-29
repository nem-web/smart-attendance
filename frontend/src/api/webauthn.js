// src/api/webauthn.js
import api from "./axiosClient";
import { startRegistration, startAuthentication } from "@simplewebauthn/browser";

function toError(error) {
  const detail = error.response?.data?.detail;
  if (detail) {
    const err = new Error(typeof detail === "string" ? detail : detail.message);
    err.code = typeof detail === "object" ? detail.code : undefined;
    err.status = error.response.status;
    return err;
  }
  return error;
}

/** Exclusive attendance-device status (no credential material). */
export async function getDeviceStatus() {
  try {
    const resp = await api.get("/webauthn/device/status");
    return resp.data;
  } catch (error) {
    throw toError(error);
  }
}

/** Email a recovery code authorizing replacement/revocation. */
export async function requestDeviceRecoveryOtp() {
  try {
    const resp = await api.post("/webauthn/device/recovery-otp");
    return resp.data;
  } catch (error) {
    throw toError(error);
  }
}

/** Revoke the active attendance device (requires the recovery code). */
export async function revokeDevice(recoveryOtp) {
  try {
    const resp = await api.post("/webauthn/device/revoke", {
      recovery_otp: recoveryOtp,
    });
    return resp.data;
  } catch (error) {
    throw toError(error);
  }
}

/**
 * Enroll the one active attendance device, or replace it.
 * Replacement requires { replacement: true, recoveryOtp } after
 * requestDeviceRecoveryOtp(); the prior credential is revoked
 * server-side before the new one becomes active.
 */
export async function registerDevice({ replacement = false, recoveryOtp } = {}) {
  try {
    const resp = await api.post("/webauthn/register/options", { replacement });
    const attResp = await startRegistration(resp.data);
    const verificationResp = await api.post("/webauthn/register/verify", {
      credential: attResp,
      recovery_otp: recoveryOtp,
    });
    return verificationResp.data; // { status, device } - no credential material
  } catch (error) {
    throw toError(error);
  }
}

/**
 * Authenticate using the registered (active) device.
 * @returns {Promise<object>} The authentication credential to send with attendance payload
 */
export async function authenticateDevice() {
  try {
    const resp = await api.post("/webauthn/authenticate/options");
    const authResp = await startAuthentication(resp.data);
    return authResp;
  } catch (error) {
    throw toError(error);
  }
}
