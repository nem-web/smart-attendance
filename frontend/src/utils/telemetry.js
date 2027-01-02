/**
 * Privacy-conscious frontend performance and error telemetry.
 *
 * Captures Core Web Vitals (TTFB, FCP, LCP, CLS, INP) and client runtime
 * errors while strictly excluding student PII, auth tokens, query strings,
 * hash fragments, stack traces, and image/base64 payloads.
 */

export const PERFORMANCE_THRESHOLDS = Object.freeze({
  LCP: { good: 2500, warn: 4000 },
  INP: { good: 200, warn: 500 },
  CLS: { good: 0.1, warn: 0.25 },
  FCP: { good: 1800, warn: 3000 },
  TTFB: { good: 800, warn: 1800 },
});

const MAX_ROUTE_LENGTH = 128;
const MAX_MESSAGE_LENGTH = 200;
const MAX_ERROR_NAME_LENGTH = 64;
const MAX_RELEASE_LENGTH = 32;
const MAX_EVENTS_PER_SESSION = 30;
const MAX_BUFFER_SIZE = 50;

const ALLOWED_VITAL_NAMES = new Set(Object.keys(PERFORMANCE_THRESHOLDS));
const ALLOWED_ERROR_SOURCES = new Set([
  "window.error",
  "unhandledrejection",
  "react.error_boundary",
]);

const FORBIDDEN_KEYS = new Set([
  "email",
  "password",
  "passwd",
  "token",
  "access_token",
  "refresh_token",
  "id_token",
  "authorization",
  "cookie",
  "cookies",
  "headers",
  "body",
  "phone",
  "roll",
  "roll_number",
  "employee_id",
  "student_id",
  "user",
  "user_id",
  "full_name",
  "student_name",
  "username",
  "user_name",
  "first_name",
  "last_name",
  "image",
  "photo",
  "avatar",
  "face_image",
  "embedding",
  "device_id",
  "device_uuid",
  "otp",
  "secret",
  "api_key",
  "stack",
]);

const DATA_URI_PATTERN =
  /data:[a-zA-Z0-9/+.-]{0,64}(?:;[^;,\s]{0,64}){0,4},[^\s"'`)]+/gi;
const JWT_PATTERN = /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g;
const AUTH_SCHEME_PATTERN = /\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+/gi;
const SECRET_KEYS =
  "(?:token|access_token|refresh_token|id_token|password|passwd|secret|api[_-]?key|authorization|cookie|otp|session|device_id|device_uuid)";
const SECRET_KV_PATTERN = new RegExp(
  `(?<![A-Za-z0-9_])(["']?${SECRET_KEYS}["']?)\\s*([:=])\\s*(?!\\[REDACTED\\](?:[\\s&,;}]|$))("[^"]*"|'[^']*'|[^\\s&,;}]+)`,
  "gi",
);
const EMAIL_PATTERN = /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g;
const PHONE_PATTERN = /(?<![A-Za-z0-9])(?:\+?\d[\d\s().-]{6,}\d)(?![A-Za-z0-9])/g;
const URL_WITH_QUERY_OR_HASH_PATTERN = /(https?:\/\/[^\s?#"'`]+)(?:[?#][^\s"'`)]*)/gi;
const LONG_ENCODED_PATTERN = /\b[A-Za-z0-9+/=_-]{48,}\b/g;

// Known static application routes (mirrors App.tsx). Any unknown or trailing
// dynamic segment is collapsed to `:id` so short numeric or named identifiers
// (e.g. `/attendance/42`, `/students/alice`) are never sent to telemetry.
const KNOWN_STATIC_ROUTES = new Set([
  "/",
  "/contributors",
  "/login",
  "/register",
  "/forgot-password",
  "/oauth-callback",
  "/dashboard",
  "/attendance",
  "/students",
  "/analytics",
  "/reports",
  "/manage-schedule",
  "/messaging",
  "/settings",
  "/add-students",
  "/parent",
  "/parent/dashboard",
  "/parent/academics",
  "/parent/reports",
  "/parent/messages",
  "/student-dashboard",
  "/student-subjects",
  "/student-forecast",
  "/student-profile",
  "/student-mark-qr",
]);

const KNOWN_ROUTE_PREFIXES = new Set([
  "contributors",
  "login",
  "register",
  "forgot-password",
  "oauth-callback",
  "dashboard",
  "attendance",
  "students",
  "analytics",
  "reports",
  "manage-schedule",
  "messaging",
  "settings",
  "add-students",
  "parent",
  "student-dashboard",
  "student-subjects",
  "student-forecast",
  "student-profile",
  "student-mark-qr",
]);

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

const sessionBuffer = [];
const seenErrorKeys = new Set();
let emittedCount = 0;
let sessionSampled = null;

/**
 * Classifies a Web Vital metric against configured thresholds.
 */
export function rateMetric(name, value) {
  const thresholds = PERFORMANCE_THRESHOLDS[name];
  if (!thresholds || typeof value !== "number" || !Number.isFinite(value) || value < 0) {
    return "unknown";
  }
  if (value <= thresholds.good) return "good";
  if (value <= thresholds.warn) return "needs-improvement";
  return "poor";
}

/**
 * Validates that a telemetry ingestion URL is HTTPS or loopback HTTP.
 */
export function sanitizeEndpoint(rawEndpoint) {
  if (typeof rawEndpoint !== "string") return "";
  const trimmed = rawEndpoint.trim();
  if (!trimmed) return "";

  try {
    const parsed = new URL(trimmed);
    const isHttps = parsed.protocol === "https:";
    const isLoopbackHttp =
      parsed.protocol === "http:" && LOOPBACK_HOSTS.has(parsed.hostname);
    if (!isHttps && !isLoopbackHttp) return "";
    // Drop credentials, query, and hash from endpoint URL
    parsed.username = "";
    parsed.password = "";
    parsed.search = "";
    parsed.hash = "";
    return parsed.toString();
  } catch {
    return "";
  }
}

/**
 * Parses and clamps sample rate to [0, 1].
 */
export function parseSampleRate(rawRate) {
  if (rawRate === undefined || rawRate === null || rawRate === "") return 1;
  const parsed = Number(rawRate);
  if (!Number.isFinite(parsed)) return 0;
  return Math.min(1, Math.max(0, parsed));
}

/**
 * Checks whether browser privacy opt-out signals are enabled.
 */
export function isPrivacyOptOut(nav = typeof navigator !== "undefined" ? navigator : undefined) {
  if (!nav) return false;
  return nav.doNotTrack === "1" || nav.globalPrivacyControl === true;
}

/**
 * Resolves effective telemetry configuration from Vite env and navigator.
 */
export function resolveTelemetryConfig(
  env = import.meta.env ?? {},
  nav = typeof navigator !== "undefined" ? navigator : undefined,
) {
  const explicitFlag = String(env.VITE_TELEMETRY_ENABLED ?? "").trim().toLowerCase();
  const endpoint = sanitizeEndpoint(env.VITE_TELEMETRY_ENDPOINT ?? "");
  const sampleRate = parseSampleRate(env.VITE_TELEMETRY_SAMPLE_RATE);
  const rawRelease = typeof env.VITE_APP_VERSION === "string" ? env.VITE_APP_VERSION.trim() : "";
  const release = rawRelease ? rawRelease.slice(0, MAX_RELEASE_LENGTH) : "";

  if (explicitFlag === "false" || explicitFlag === "0" || explicitFlag === "off") {
    return { enabled: false, reason: "env-disabled", endpoint: "", sampleRate: 0, release };
  }

  if (isPrivacyOptOut(nav)) {
    return { enabled: false, reason: "privacy-opt-out", endpoint: "", sampleRate: 0, release };
  }

  if (sampleRate <= 0) {
    return { enabled: false, reason: "sample-rate-zero", endpoint: "", sampleRate: 0, release };
  }

  const enabled = explicitFlag === "true" || explicitFlag === "1" || Boolean(endpoint);
  return {
    enabled,
    reason: enabled ? "enabled" : "not-configured",
    endpoint,
    sampleRate,
    release,
  };
}

/**
 * Normalizes a URL or path to a safe route template with no origin, query,
 * hash fragment, emails, tokens, or dynamic record identifiers.
 */
export function sanitizeRoute(rawUrl) {
  if (typeof rawUrl !== "string" || !rawUrl.trim()) return "/";

  let pathname = rawUrl.trim();
  try {
    const parsed = new URL(pathname, "https://app.local");
    pathname = parsed.pathname;
  } catch {
    return "/unknown";
  }

  const segments = pathname.split("/").filter(Boolean);
  if (segments.length === 0) return "/";

  const candidate = `/${segments.join("/")}`;
  if (KNOWN_STATIC_ROUTES.has(candidate)) {
    return candidate.slice(0, MAX_ROUTE_LENGTH);
  }

  const normalizedSegments = segments.map((segment, index) => {
    let decoded = segment;
    try {
      decoded = decodeURIComponent(segment);
    } catch {
      return ":id";
    }
    if (index === 0 && KNOWN_ROUTE_PREFIXES.has(decoded)) {
      return decoded;
    }
    const prefix = `/${segments.slice(0, index + 1).join("/")}`;
    if (KNOWN_STATIC_ROUTES.has(prefix)) {
      return decoded;
    }
    return ":id";
  });

  const route = `/${normalizedSegments.join("/")}`;
  return route.slice(0, MAX_ROUTE_LENGTH) || "/";
}

/**
 * Strips tokens, credentials, emails, phone numbers, URL queries/hashes,
 * data URIs, and long encoded blobs from free-form text.
 */
export function sanitizeText(input, maxLength = MAX_MESSAGE_LENGTH) {
  if (input === null || input === undefined) return "";
  let text = String(input);
  if (!text) return "";

  text = text.replace(DATA_URI_PATTERN, "[REDACTED_DATA]");
  text = text.replace(URL_WITH_QUERY_OR_HASH_PATTERN, "$1");
  text = text.replace(AUTH_SCHEME_PATTERN, "$1 [REDACTED_TOKEN]");
  text = text.replace(JWT_PATTERN, "[REDACTED_TOKEN]");
  text = text.replace(SECRET_KV_PATTERN, "$1$2[REDACTED]");
  text = text.replace(EMAIL_PATTERN, "[REDACTED_EMAIL]");
  text = text.replace(PHONE_PATTERN, "[REDACTED_PHONE]");
  text = text.replace(LONG_ENCODED_PATTERN, "[REDACTED_DATA]");
  text = text.replace(/\s+/g, " ").trim();

  if (text.length > maxLength) {
    return `${text.slice(0, Math.max(0, maxLength - 3))}...`;
  }
  return text;
}

/**
 * Detects whether a payload contains forbidden keys or recognizable PII,
 * tokens, or image data URIs.
 */
export function containsSensitiveData(value) {
  if (value === null || value === undefined) return false;

  if (typeof value === "string") {
    return (
      new RegExp(DATA_URI_PATTERN.source, "i").test(value) ||
      new RegExp(JWT_PATTERN.source).test(value) ||
      new RegExp(AUTH_SCHEME_PATTERN.source, "i").test(value) ||
      new RegExp(EMAIL_PATTERN.source).test(value) ||
      new RegExp(SECRET_KV_PATTERN.source, "i").test(value)
    );
  }

  if (Array.isArray(value)) {
    return value.some(containsSensitiveData);
  }

  if (typeof value === "object") {
    return Object.entries(value).some(([key, entryValue]) => {
      if (FORBIDDEN_KEYS.has(key.toLowerCase())) return true;
      return containsSensitiveData(entryValue);
    });
  }

  return false;
}

function getCurrentRoute() {
  if (typeof window === "undefined" || !window.location) return "/";
  return sanitizeRoute(window.location.pathname);
}

/**
 * Builds an allowlisted web vital payload. Extra keys are dropped.
 */
export function buildVitalEvent({ name, value, route, timestamp, release } = {}) {
  if (!ALLOWED_VITAL_NAMES.has(name)) return null;
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) return null;

  const rounded = name === "CLS" ? Math.round(value * 10000) / 10000 : Math.round(value);
  const event = {
    type: "web_vital",
    name,
    value: rounded,
    rating: rateMetric(name, rounded),
    route: sanitizeRoute(route ?? getCurrentRoute()),
    timestamp: typeof timestamp === "number" && Number.isFinite(timestamp) ? timestamp : Date.now(),
  };
  if (release) {
    event.release = String(release).slice(0, MAX_RELEASE_LENGTH);
  }
  return event;
}

/**
 * Builds an allowlisted client error payload with sensitive fields stripped.
 */
export function buildErrorEvent({ error, message, errorName, source, route, timestamp, release } = {}) {
  const safeSource = ALLOWED_ERROR_SOURCES.has(source) ? source : "window.error";
  const rawName = errorName ?? error?.name ?? "Error";
  const rawMessage = message ?? error?.message ?? (typeof error === "string" ? error : "Unknown client error");

  const safeName = sanitizeText(rawName, MAX_ERROR_NAME_LENGTH).replace(/[^A-Za-z0-9_.-]/g, "") || "Error";
  const safeMessage = sanitizeText(rawMessage, MAX_MESSAGE_LENGTH) || "Unknown client error";

  const event = {
    type: "client_error",
    source: safeSource,
    errorName: safeName,
    message: safeMessage,
    route: sanitizeRoute(route ?? getCurrentRoute()),
    timestamp: typeof timestamp === "number" && Number.isFinite(timestamp) ? timestamp : Date.now(),
  };
  if (release) {
    event.release = String(release).slice(0, MAX_RELEASE_LENGTH);
  }
  return event;
}

function sendPayload(endpoint, event) {
  if (!endpoint) return false;
  if (containsSensitiveData(event)) return false;

  const serialized = JSON.stringify(event);

  // Always use keepalive fetch with credentials omitted so cookies/auth state
  // are never sent. navigator.sendBeacon forces credentials: "include".
  try {
    if (typeof fetch === "function") {
      Promise.resolve(
        fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: serialized,
          keepalive: true,
          credentials: "omit",
          mode: "cors",
        }),
      ).catch(() => {});
      return true;
    }
  } catch {
    // Telemetry must never throw into application code.
  }

  return false;
}

function recordEvent(event, config, onEvent) {
  if (!event || !config.enabled) return false;
  if (emittedCount >= MAX_EVENTS_PER_SESSION) return false;
  if (containsSensitiveData(event)) return false;

  emittedCount += 1;
  sessionBuffer.push(event);
  if (sessionBuffer.length > MAX_BUFFER_SIZE) {
    sessionBuffer.shift();
  }

  if (typeof onEvent === "function") {
    try {
      onEvent(event);
    } catch {
      // Never let custom handlers break app execution.
    }
  }

  if (config.endpoint) {
    sendPayload(config.endpoint, event);
  }

  return true;
}

/**
 * Reports a sanitized client error (e.g., from React ErrorBoundary).
 */
export function reportClientError(error, options = {}) {
  try {
    const config = options.config ?? resolveTelemetryConfig();
    if (!config.enabled) return null;
    // Reuse the session sampling decision established by initTelemetry so
    // ErrorBoundary errors do not bypass sampling.
    if (!options.config && sessionSampled === false) return null;

    const event = buildErrorEvent({
      error,
      message: options.message,
      errorName: options.errorName,
      source: options.source ?? "react.error_boundary",
      route: options.route,
      release: config.release,
    });
    if (!event) return null;

    const dedupKey = `${event.source}:${event.errorName}:${event.message}:${event.route}`;
    if (seenErrorKeys.has(dedupKey)) return null;
    seenErrorKeys.add(dedupKey);

    recordEvent(event, config, options.onEvent);
    return event;
  } catch {
    return null;
  }
}

/**
 * Returns a read-only snapshot of buffered sanitized events for diagnostics/tests.
 */
export function getTelemetryBuffer() {
  return sessionBuffer.map((event) => ({ ...event }));
}

/**
 * Clears in-memory telemetry counters, buffer, and sampling decision (used by tests).
 */
export function resetTelemetryState() {
  sessionBuffer.length = 0;
  seenErrorKeys.clear();
  emittedCount = 0;
  sessionSampled = null;
}

/**
 * Computes INP from a Map of interactionId -> longest duration (ms),
 * ignoring one worst outlier per 50 interactions per the Web Vitals spec.
 */
export function computeInpFromInteractions(interactions) {
  if (!interactions || interactions.size === 0) return null;
  const sortedDesc = Array.from(interactions.values())
    .filter((d) => typeof d === "number" && Number.isFinite(d) && d >= 0)
    .sort((a, b) => b - a);
  if (sortedDesc.length === 0) return null;
  const index = Math.min(Math.floor(sortedDesc.length / 50), sortedDesc.length - 1);
  return sortedDesc[index];
}

/**
 * Initializes Core Web Vitals observers and global error listeners.
 * Returns a cleanup function that disconnects observers and removes listeners.
 *
 * Note: session-accumulated metrics (CLS, INP) attribute to the initial
 * document route captured here.
 */
export function initTelemetry(options = {}) {
  const config = options.config ?? resolveTelemetryConfig();
  if (!config.enabled) {
    sessionSampled = false;
    return () => {};
  }

  const randomFn = typeof options.random === "function" ? options.random : Math.random;
  sessionSampled = config.sampleRate >= 1 || randomFn() < config.sampleRate;
  if (!sessionSampled) {
    return () => {};
  }

  if (typeof window === "undefined") {
    return () => {};
  }

  const cleanups = [];
  const reportedVitals = new Set();
  const initRoute = getCurrentRoute();

  const emitVital = (name, value) => {
    const event = buildVitalEvent({
      name,
      value,
      route: initRoute,
      release: config.release,
    });
    if (!event) return;
    recordEvent(event, config, options.onEvent);
  };

  // TTFB from Navigation Timing API
  try {
    const navEntries = performance?.getEntriesByType?.("navigation") ?? [];
    const navEntry = navEntries[0];
    if (navEntry && Number.isFinite(navEntry.responseStart) && navEntry.responseStart >= 0) {
      reportedVitals.add("TTFB");
      emitVital("TTFB", Math.max(0, navEntry.responseStart));
    }
  } catch {
    // Ignore unsupported performance APIs.
  }

  // FCP from paint entries when already available
  try {
    const paintEntries = performance?.getEntriesByType?.("paint") ?? [];
    const fcpEntry = paintEntries.find((entry) => entry.name === "first-contentful-paint");
    if (fcpEntry && Number.isFinite(fcpEntry.startTime)) {
      reportedVitals.add("FCP");
      emitVital("FCP", fcpEntry.startTime);
    }
  } catch {
    // Ignore unsupported performance APIs.
  }

  if (typeof PerformanceObserver === "function") {
    const observe = (type, handler, observerOpts = {}) => {
      try {
        const observer = new PerformanceObserver((list) => {
          try {
            handler(list.getEntries());
          } catch {
            // Never disrupt page rendering.
          }
        });
        observer.observe({ type, buffered: true, ...observerOpts });
        cleanups.push(() => observer.disconnect());
      } catch {
        // Entry type unsupported in this browser.
      }
    };

    if (!reportedVitals.has("FCP")) {
      observe("paint", (entries) => {
        for (const entry of entries) {
          if (entry.name === "first-contentful-paint" && !reportedVitals.has("FCP")) {
            reportedVitals.add("FCP");
            emitVital("FCP", entry.startTime);
          }
        }
      });
    }

    let latestLcp = null;
    observe("largest-contentful-paint", (entries) => {
      const last = entries[entries.length - 1];
      if (last && Number.isFinite(last.startTime)) {
        latestLcp = last.startTime;
      }
    });

    // CLS session-window aggregation: a new window starts when the gap between
    // consecutive shifts is >= 1s or total window duration reaches >= 5s.
    let clsMaxValue = 0;
    let clsWindowValue = 0;
    let clsWindowStart = 0;
    let clsPrevTime = 0;
    observe("layout-shift", (entries) => {
      for (const entry of entries) {
        if (entry.hadRecentInput || !Number.isFinite(entry.value)) continue;
        const startTime = Number.isFinite(entry.startTime) ? entry.startTime : 0;
        if (
          clsWindowValue > 0 &&
          (startTime - clsPrevTime >= 1000 || startTime - clsWindowStart >= 5000)
        ) {
          clsWindowValue = entry.value;
          clsWindowStart = startTime;
        } else {
          if (clsWindowValue === 0) clsWindowStart = startTime;
          clsWindowValue += entry.value;
        }
        clsPrevTime = startTime;
        if (clsWindowValue > clsMaxValue) {
          clsMaxValue = clsWindowValue;
        }
      }
    });

    // INP grouped by interactionId with standard outlier exclusion (1 per 50).
    const interactions = new Map();
    observe(
      "event",
      (entries) => {
        for (const entry of entries) {
          if (entry.interactionId && Number.isFinite(entry.duration)) {
            const prev = interactions.get(entry.interactionId) ?? 0;
            if (entry.duration > prev) {
              interactions.set(entry.interactionId, entry.duration);
            }
          }
        }
      },
      { durationThreshold: 40 },
    );

    let lastReportedCls = null;
    let lastReportedInp = null;
    const flushVitals = () => {
      if (latestLcp !== null && !reportedVitals.has("LCP")) {
        reportedVitals.add("LCP");
        emitVital("LCP", latestLcp);
      }
      // Allow CLS and INP to update if the page becomes visible again and
      // experiences later shifts or slower interactions before final unload.
      const roundedCls = Math.round(clsMaxValue * 10000) / 10000;
      if (lastReportedCls === null || roundedCls !== lastReportedCls) {
        lastReportedCls = roundedCls;
        emitVital("CLS", roundedCls);
      }
      const inpValue = computeInpFromInteractions(interactions);
      if (inpValue !== null) {
        const roundedInp = Math.round(inpValue);
        if (lastReportedInp === null || roundedInp !== lastReportedInp) {
          lastReportedInp = roundedInp;
          emitVital("INP", roundedInp);
        }
      }
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        flushVitals();
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("pagehide", flushVitals, { once: true });
    cleanups.push(() => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("pagehide", flushVitals);
    });
  }

  const handleWindowError = (event) => {
    reportClientError(event?.error ?? event?.message, {
      source: "window.error",
      errorName: event?.error?.name,
      message: event?.error?.message ?? event?.message,
      config,
      onEvent: options.onEvent,
    });
  };

  const handleUnhandledRejection = (event) => {
    const reason = event?.reason;
    reportClientError(reason, {
      source: "unhandledrejection",
      errorName: reason?.name ?? "UnhandledRejection",
      message: reason?.message ?? (typeof reason === "string" ? reason : "Unhandled promise rejection"),
      config,
      onEvent: options.onEvent,
    });
  };

  window.addEventListener("error", handleWindowError);
  window.addEventListener("unhandledrejection", handleUnhandledRejection);
  cleanups.push(() => {
    window.removeEventListener("error", handleWindowError);
    window.removeEventListener("unhandledrejection", handleUnhandledRejection);
  });

  return () => {
    for (const cleanup of cleanups) {
      try {
        cleanup();
      } catch {
        // Ignore cleanup errors.
      }
    }
  };
}
