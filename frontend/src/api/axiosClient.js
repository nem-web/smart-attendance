import axios from "axios";
import { getOrCreateDeviceUUID } from "../utils/deviceBinding"; // Update path if needed
import { updateOfflineSession } from "../utils/offlineStorage";
import { removeBrowserPushSubscription } from "../utils/pushSubscription";
import { getApiBaseUrl } from "./apiBase";

const api = axios.create({
  baseURL: getApiBaseUrl(),
  withCredentials: true,
});

api.interceptors.request.use((config) => {
  const token = localStorage.getItem("token");
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }

  // Add Correlation ID for tracing
  const existingCorrelationId =
    config.headers["X-Correlation-ID"] ?? config.headers["x-correlation-id"];
  if (!existingCorrelationId && typeof crypto !== "undefined" && crypto.randomUUID) {
    config.headers["X-Correlation-ID"] = crypto.randomUUID();
  }

  // Ensure every request has the Device ID attached
  config.headers["X-Device-ID"] = getOrCreateDeviceUUID();
  return config;
});

// Tabs share localStorage, so only one of them may refresh at a time
const withTabLock = (task) =>
  navigator.locks ? navigator.locks.request("refresh-session", task) : task();

const REFRESH_TIMEOUT_MS = 30_000;

const endSession = async () => {
  // Preserve device UUID before clearing storage on refresh failure
  const currentDeviceId = localStorage.getItem("device_uuid");
  localStorage.clear();
  if (currentDeviceId) {
    localStorage.setItem("device_uuid", currentDeviceId);
  }
  await updateOfflineSession();
  await removeBrowserPushSubscription();
  window.location.href = "/login";
};

const requestNewTokens = async (rejectedAuthorization) => {
  // Another request or tab may have refreshed while this one was waiting
  const token = localStorage.getItem("token");
  if (token && `Bearer ${token}` !== rejectedAuthorization) return;

  const refreshToken = localStorage.getItem("refresh_token");
  // False after a logout or a new login, whose tokens must stay as they are
  const isSameSession = () =>
    Boolean(refreshToken) && localStorage.getItem("refresh_token") === refreshToken;
  if (!isSameSession()) throw new Error("Signed out");

  let data;
  try {
    // The timeout releases the lock, so a stalled refresh cannot block every tab
    ({ data } = await axios.post(
      "/auth/refresh-token",
      { refresh_token: refreshToken },
      { timeout: REFRESH_TIMEOUT_MS }
    ));
  } catch (error) {
    // Without an answer (offline, timeout) the refresh token may still be valid
    if (error.response && isSameSession()) await endSession();
    throw error;
  }
  if (!isSameSession()) throw new Error("The session changed during the refresh");

  localStorage.setItem("token", data.token);
  if (data.refresh_token) {
    localStorage.setItem("refresh_token", data.refresh_token);
  }
  updateOfflineSession();
};

// A refresh token works only once, so requests that fail together share one refresh
let currentRefresh = null;
const refreshSession = (rejectedAuthorization) => {
  currentRefresh ??= withTabLock(() => requestNewTokens(rejectedAuthorization)).finally(
    () => {
      currentRefresh = null;
    }
  );
  return currentRefresh;
};

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config;
    
    // Safely extract detail (it might be a string or an object depending on the error)
    const detail = error.response?.data?.detail;

    /* ===============================
       1. DEVICE BINDING → OTP FLOW
       =============================== */
    // Check if detail is an object (new backend format) or string
    const isDeviceBindingError = 
      typeof detail === "object" 
        ? detail?.message === "DEVICE_BINDING_REQUIRED"
        : detail === "DEVICE_BINDING_REQUIRED";

    if (error.response?.status === 403 && isDeviceBindingError) {
      
      // CRITICAL FIX: If the backend generated a new device ID, save it immediately!
      if (typeof detail === "object" && detail?.device_id) {
        localStorage.setItem("device_uuid", detail.device_id);
      }

      let email = "";
      try {
        const userStr = localStorage.getItem("user");
        if (userStr) email = JSON.parse(userStr).email;
      } catch (e) {
        console.error("Failed to parse user", e);
      }

      sessionStorage.setItem(
        "deviceBindingRequired",
        JSON.stringify({
          email: email,
          timestamp: Date.now(),
        })
      );

      const { toast } = await import("react-hot-toast");
      toast.error("New device detected. Please verify with OTP.", {
        duration: 5000,
        position: "top-center",
      });

      return Promise.reject(error);
    }

    /* ===============================
       2. SESSION CONFLICT
       =============================== */
    if (
      error.response?.status === 401 &&
      typeof detail === "string" &&
      detail.includes("SESSION_CONFLICT")
    ) {
      const { toast } = await import("react-hot-toast");

      // CRITICAL FIX: Preserve device UUID before clearing storage
      const currentDeviceId = localStorage.getItem("device_uuid");
      localStorage.clear();
      sessionStorage.clear();
      if (currentDeviceId) {
        localStorage.setItem("device_uuid", currentDeviceId);
      }
      updateOfflineSession();
      removeBrowserPushSubscription();

      toast.error(
        "You have been logged out because this account was logged in on another device",
        { duration: 5000, position: "top-center" }
      );

      setTimeout(() => {
        window.location.href = "/login";
      }, 1000);

      return Promise.reject(error);
    }

    /* ===============================
       3. TOKEN REFRESH
       =============================== */
    if (error.response?.status === 401 && !originalRequest._retry) {
      originalRequest._retry = true;

      if (localStorage.getItem("refresh_token")) {
        try {
          await refreshSession(originalRequest.headers.Authorization);
        } catch {
          return Promise.reject(error);
        }
        // The request interceptor adds the new token
        return api(originalRequest);
      }
    }

    return Promise.reject(error);
  }
);

export default api;