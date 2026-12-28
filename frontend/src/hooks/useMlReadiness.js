import { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";

export const DEFAULT_READINESS_OPTIONS = Object.freeze({
  requestTimeoutMs: 5000,
  initialBackoffMs: 2000,
  backoffFactor: 1.5,
  maxBackoffMs: 30000,
  maxRetries: 8,
  readyPollIntervalMs: 60000,
});

/**
 * Builds the canonical ML readiness endpoint URL (`<base>/health/ready`).
 * Returns an empty string if the configured URL is missing or invalid.
 */
export function buildReadinessUrl(rawBaseUrl = import.meta.env.VITE_ML_SERVICE_URL) {
  if (typeof rawBaseUrl !== "string") return "";
  const trimmed = rawBaseUrl.trim();
  if (!trimmed) return "";

  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return "";
    }
    const basePath = parsed.pathname.replace(/\/+$/, "");
    parsed.pathname = `${basePath}/health/ready`;
    parsed.search = "";
    parsed.hash = "";
    return parsed.toString();
  } catch {
    return "";
  }
}

/**
 * Interprets a readiness probe HTTP response strictly.
 * Only HTTP 200 with `{ ready: true, status: "ready" }` counts as ready.
 */
export function parseReadinessResponse(httpStatus, data) {
  if (
    httpStatus === 200 &&
    data &&
    typeof data === "object" &&
    data.ready === true &&
    data.status === "ready"
  ) {
    return { status: "ready", phase: "ready", terminal: false };
  }

  if (httpStatus === 503 && data && typeof data === "object") {
    if (data.phase === "failed") {
      return { status: "unavailable", phase: "failed", terminal: true };
    }
    if (data.phase === "starting" || data.phase === "warming_up") {
      return { status: "warming-up", phase: data.phase, terminal: false };
    }
  }

  return { status: "retrying", phase: "unexpected", terminal: false };
}

/**
 * Computes bounded exponential backoff delay in milliseconds.
 */
export function computeBackoffDelay(
  attempt,
  {
    initialBackoffMs = DEFAULT_READINESS_OPTIONS.initialBackoffMs,
    backoffFactor = DEFAULT_READINESS_OPTIONS.backoffFactor,
    maxBackoffMs = DEFAULT_READINESS_OPTIONS.maxBackoffMs,
  } = {},
) {
  const safeAttempt = Math.max(0, attempt);
  const raw = initialBackoffMs * Math.pow(backoffFactor, safeAttempt);
  return Math.min(maxBackoffMs, Math.round(raw));
}

/**
 * Polls the ML service `/health/ready` endpoint with bounded exponential backoff.
 * Never reports readiness from the service root or before warm-up completes.
 */
export function useMlReadiness(options = {}) {
  const {
    baseUrl = import.meta.env.VITE_ML_SERVICE_URL,
    enabled = true,
    requestTimeoutMs = DEFAULT_READINESS_OPTIONS.requestTimeoutMs,
    initialBackoffMs = DEFAULT_READINESS_OPTIONS.initialBackoffMs,
    backoffFactor = DEFAULT_READINESS_OPTIONS.backoffFactor,
    maxBackoffMs = DEFAULT_READINESS_OPTIONS.maxBackoffMs,
    maxRetries = DEFAULT_READINESS_OPTIONS.maxRetries,
    readyPollIntervalMs = DEFAULT_READINESS_OPTIONS.readyPollIntervalMs,
  } = options;

  const readinessUrl = buildReadinessUrl(baseUrl);

  const [state, setState] = useState(() => ({
    status: readinessUrl ? "checking" : "unavailable",
    phase: readinessUrl ? "starting" : "unconfigured",
    attempt: 0,
    nextRetryInMs: null,
  }));

  const timerRef = useRef(null);
  const abortRef = useRef(null);
  const mountedRef = useRef(true);
  const retryTriggerRef = useRef(null);

  const clearScheduled = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;

    if (!enabled || !readinessUrl) {
      return () => {
        mountedRef.current = false;
        clearScheduled();
      };
    }

    let cancelled = false;

    const scheduleNext = (delayMs, nextAttempt) => {
      if (cancelled || !mountedRef.current) return;
      timerRef.current = setTimeout(() => {
        runProbe(nextAttempt);
      }, delayMs);
    };

    const runProbe = async (attempt) => {
      if (cancelled || !mountedRef.current) return;

      if (typeof navigator !== "undefined" && navigator.onLine === false) {
        return;
      }

      clearScheduled();
      const controller = new AbortController();
      abortRef.current = controller;

      const timeoutId = setTimeout(() => {
        controller.abort();
      }, requestTimeoutMs);

      try {
        const response = await axios.get(readinessUrl, {
          signal: controller.signal,
          validateStatus: () => true,
          withCredentials: false,
        });
        clearTimeout(timeoutId);

        if (cancelled || !mountedRef.current) return;

        const parsed = parseReadinessResponse(response.status, response.data);

        if (parsed.status === "ready") {
          setState({
            status: "ready",
            phase: "ready",
            attempt: 0,
            nextRetryInMs: null,
          });
          scheduleNext(readyPollIntervalMs, 0);
          return;
        }

        if (parsed.terminal) {
          setState({
            status: "unavailable",
            phase: parsed.phase,
            attempt,
            nextRetryInMs: null,
          });
          return;
        }

        const nextAttempt = attempt + 1;
        if (nextAttempt >= maxRetries) {
          setState({
            status: "unavailable",
            phase: parsed.phase,
            attempt: nextAttempt,
            nextRetryInMs: null,
          });
          return;
        }

        const delayMs = computeBackoffDelay(attempt, {
          initialBackoffMs,
          backoffFactor,
          maxBackoffMs,
        });

        setState({
          status: parsed.status,
          phase: parsed.phase,
          attempt: nextAttempt,
          nextRetryInMs: delayMs,
        });
        scheduleNext(delayMs, nextAttempt);
      } catch {
        clearTimeout(timeoutId);
        if (cancelled || !mountedRef.current) return;

        const nextAttempt = attempt + 1;
        if (nextAttempt >= maxRetries) {
          setState({
            status: "unavailable",
            phase: "unreachable",
            attempt: nextAttempt,
            nextRetryInMs: null,
          });
          return;
        }

        const delayMs = computeBackoffDelay(attempt, {
          initialBackoffMs,
          backoffFactor,
          maxBackoffMs,
        });

        setState({
          status: "retrying",
          phase: "unreachable",
          attempt: nextAttempt,
          nextRetryInMs: delayMs,
        });
        scheduleNext(delayMs, nextAttempt);
      }
    };

    retryTriggerRef.current = () => {
      if (cancelled || !mountedRef.current) return;
      clearScheduled();
      setState({
        status: "checking",
        phase: "starting",
        attempt: 0,
        nextRetryInMs: null,
      });
      scheduleNext(0, 0);
    };

    const handleOnline = () => {
      if (retryTriggerRef.current) {
        retryTriggerRef.current();
      }
    };

    if (typeof window !== "undefined") {
      window.addEventListener("online", handleOnline);
    }

    scheduleNext(0, 0);

    return () => {
      cancelled = true;
      mountedRef.current = false;
      retryTriggerRef.current = null;
      if (typeof window !== "undefined") {
        window.removeEventListener("online", handleOnline);
      }
      clearScheduled();
    };
  }, [
    enabled,
    readinessUrl,
    requestTimeoutMs,
    initialBackoffMs,
    backoffFactor,
    maxBackoffMs,
    maxRetries,
    readyPollIntervalMs,
    clearScheduled,
  ]);

  const retry = useCallback(() => {
    if (retryTriggerRef.current) {
      retryTriggerRef.current();
    }
  }, []);

  const effectiveStatus = !readinessUrl ? "unavailable" : state.status;

  return {
    status: effectiveStatus,
    phase: !readinessUrl ? "unconfigured" : state.phase,
    attempt: state.attempt,
    maxRetries,
    nextRetryInMs: state.nextRetryInMs,
    isReady: effectiveStatus === "ready",
    retry,
  };
}
