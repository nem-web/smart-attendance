import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  buildErrorEvent,
  buildVitalEvent,
  computeInpFromInteractions,
  containsSensitiveData,
  getTelemetryBuffer,
  initTelemetry,
  parseSampleRate,
  rateMetric,
  reportClientError,
  resetTelemetryState,
  resolveTelemetryConfig,
  sanitizeEndpoint,
  sanitizeRoute,
  sanitizeText,
} from "../telemetry";

describe("telemetry configuration and opt-out", () => {
  it("disables telemetry when VITE_TELEMETRY_ENABLED is false even with an endpoint", () => {
    const config = resolveTelemetryConfig(
      {
        VITE_TELEMETRY_ENABLED: "false",
        VITE_TELEMETRY_ENDPOINT: "https://telemetry.example.com/events",
      },
      { doNotTrack: "0", globalPrivacyControl: false },
    );
    expect(config.enabled).toBe(false);
    expect(config.reason).toBe("env-disabled");
  });

  it("respects Do Not Track and Global Privacy Control opt-out signals", () => {
    expect(
      resolveTelemetryConfig(
        {
          VITE_TELEMETRY_ENABLED: "true",
          VITE_TELEMETRY_ENDPOINT: "https://telemetry.example.com/events",
        },
        { doNotTrack: "1", globalPrivacyControl: false },
      ),
    ).toMatchObject({ enabled: false, reason: "privacy-opt-out" });

    expect(
      resolveTelemetryConfig(
        {
          VITE_TELEMETRY_ENABLED: "true",
          VITE_TELEMETRY_ENDPOINT: "https://telemetry.example.com/events",
        },
        { doNotTrack: "0", globalPrivacyControl: true },
      ),
    ).toMatchObject({ enabled: false, reason: "privacy-opt-out" });
  });

  it("stays disabled by default when no endpoint or flag is configured", () => {
    const config = resolveTelemetryConfig({}, {});
    expect(config.enabled).toBe(false);
    expect(config.reason).toBe("not-configured");
  });

  it("enables telemetry when a valid HTTPS endpoint or explicit flag is provided", () => {
    expect(
      resolveTelemetryConfig(
        { VITE_TELEMETRY_ENDPOINT: "https://telemetry.example.com/ingest?debug=1#frag" },
        {},
      ),
    ).toMatchObject({
      enabled: true,
      endpoint: "https://telemetry.example.com/ingest",
      sampleRate: 1,
    });

    expect(
      resolveTelemetryConfig({ VITE_TELEMETRY_ENABLED: "true" }, {}),
    ).toMatchObject({ enabled: true, endpoint: "" });
  });

  it("rejects insecure remote HTTP and non-HTTP endpoints", () => {
    expect(sanitizeEndpoint("http://telemetry.example.com/ingest")).toBe("");
    expect(sanitizeEndpoint("javascript:alert(1)")).toBe("");
    expect(sanitizeEndpoint("data:text/plain,abc")).toBe("");
    expect(sanitizeEndpoint("http://127.0.0.1:5173/__telemetry")).toBe(
      "http://127.0.0.1:5173/__telemetry",
    );
    expect(sanitizeEndpoint("http://localhost:8000/metrics")).toBe(
      "http://localhost:8000/metrics",
    );
  });

  it("clamps and validates sample rate", () => {
    expect(parseSampleRate(undefined)).toBe(1);
    expect(parseSampleRate("0")).toBe(0);
    expect(parseSampleRate("0.25")).toBe(0.25);
    expect(parseSampleRate("2")).toBe(1);
    expect(parseSampleRate("-1")).toBe(0);
    expect(parseSampleRate("invalid")).toBe(0);
  });
});

describe("telemetry PII, token, and image redaction", () => {
  it("strips origin, query, hash, and dynamic or non-static route segments", () => {
    expect(
      sanitizeRoute("/oauth-callback?token=secret-value&email=student@school.edu#refresh_token=xyz"),
    ).toBe("/oauth-callback");
    expect(
      sanitizeRoute("https://app.example.com/students/507f1f77bcf86cd799439011/attendance"),
    ).toBe("/students/:id/:id");
    expect(
      sanitizeRoute("/students/550e8400-e29b-41d4-a716-446655440000"),
    ).toBe("/students/:id");
    expect(sanitizeRoute("/students/123456")).toBe("/students/:id");
    expect(sanitizeRoute("/attendance/42")).toBe("/attendance/:id");
    expect(sanitizeRoute("/students/alice")).toBe("/students/:id");
    expect(sanitizeRoute("/parent/dashboard")).toBe("/parent/dashboard");
    expect(sanitizeRoute("/parent/secret-child")).toBe("/parent/:id");
    expect(sanitizeRoute("/users/alice@university.edu")).toBe("/:id/:id");
  });

  it("redacts tokens, emails, phone numbers, secrets, and face image data URIs", () => {
    const fakeToken = [
      "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
      "eyJzdWIiOiIxMjM0NTY3ODkwIn0",
      "signaturePart1234567890",
    ].join(".");
    const raw =
      `Failed for alice@university.edu (+91 98765 43210) ` +
      `Bearer ${fakeToken} password=mysecret {"token":"quoted-secret"} ` +
      `https://api.example.com/students?email=alice@university.edu#hash ` +
      `data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/`;

    const sanitized = sanitizeText(raw, 400);
    expect(sanitized).not.toContain("alice@university.edu");
    expect(sanitized).not.toContain("98765");
    expect(sanitized).not.toContain(fakeToken);
    expect(sanitized).not.toContain("mysecret");
    expect(sanitized).not.toContain("quoted-secret");
    expect(sanitized).not.toContain("?email=");
    expect(sanitized).not.toContain("data:image");
    expect(sanitized).toContain("[REDACTED_EMAIL]");
    expect(sanitized).toContain("[REDACTED_PHONE]");
    expect(sanitized).toContain("[REDACTED_TOKEN]");
    expect(sanitized).toContain("[REDACTED_DATA]");
    expect(containsSensitiveData(sanitized)).toBe(false);
    expect(containsSensitiveData('Request failed {"password":"fixture-secret"}')).toBe(true);
    expect(containsSensitiveData("Request failed password=fixture-secret")).toBe(true);
    expect(containsSensitiveData("Request failed password=[REDACTED]")).toBe(false);
  });

  it("handles malformed data URIs with many semicolons in linear time", () => {
    const malformed = `data:image/jpeg${";".repeat(40)}`;
    const start = performance.now();
    sanitizeText(malformed);
    containsSensitiveData(malformed);
    expect(performance.now() - start).toBeLessThan(100);
  });

  it("drops forbidden extra properties when building events", () => {
    const vital = buildVitalEvent({
      name: "LCP",
      value: 1234.6,
      route: "/dashboard?token=abc",
      timestamp: 1000,
      email: "student@school.edu",
      token: "secret",
      image: "data:image/png;base64,AAAA",
    });

    expect(vital).toEqual({
      type: "web_vital",
      name: "LCP",
      value: 1235,
      rating: "good",
      route: "/dashboard",
      timestamp: 1000,
    });
    expect(containsSensitiveData(vital)).toBe(false);

    const errEvent = buildErrorEvent({
      error: new Error("Request failed for bob@school.edu"),
      source: "react.error_boundary",
      route: "/oauth-callback#token=abc",
      timestamp: 2000,
      password: "hidden",
      face_image: "data:image/png;base64,BBBB",
    });

    expect(errEvent).toEqual({
      type: "client_error",
      source: "react.error_boundary",
      errorName: "Error",
      message: "Request failed for [REDACTED_EMAIL]",
      route: "/oauth-callback",
      timestamp: 2000,
    });
    expect(containsSensitiveData(errEvent)).toBe(false);
  });

  it("classifies Core Web Vitals ratings accurately", () => {
    expect(rateMetric("LCP", 2000)).toBe("good");
    expect(rateMetric("LCP", 3200)).toBe("needs-improvement");
    expect(rateMetric("LCP", 4500)).toBe("poor");
    expect(rateMetric("CLS", 0.05)).toBe("good");
    expect(rateMetric("CLS", 0.15)).toBe("needs-improvement");
    expect(rateMetric("CLS", 0.3)).toBe("poor");
    expect(rateMetric("UNKNOWN", 10)).toBe("unknown");
  });
});

describe("telemetry runtime capture and deduplication", () => {
  beforeEach(() => {
    resetTelemetryState();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("deduplicates repeated identical errors and omits credentials even when sendBeacon exists", () => {
    const fetchSpy = vi.fn().mockResolvedValue({ ok: true });
    const beaconSpy = vi.fn().mockReturnValue(true);
    vi.stubGlobal("fetch", fetchSpy);
    Object.defineProperty(navigator, "sendBeacon", {
      value: beaconSpy,
      configurable: true,
    });

    const config = {
      enabled: true,
      endpoint: "http://127.0.0.1:5174/__telemetry",
      sampleRate: 1,
      release: "test",
    };

    const first = reportClientError(
      new TypeError('Boom {"password":"hidden-value"} for alice@school.edu'),
      { config, route: "/dashboard?token=abc" },
    );
    const duplicate = reportClientError(
      new TypeError('Boom {"password":"hidden-value"} for alice@school.edu'),
      { config, route: "/dashboard?token=xyz" },
    );

    expect(first).not.toBeNull();
    expect(duplicate).toBeNull();
    expect(getTelemetryBuffer()).toHaveLength(1);
    expect(beaconSpy).not.toHaveBeenCalled();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(fetchSpy).toHaveBeenCalledWith(
      "http://127.0.0.1:5174/__telemetry",
      expect.objectContaining({
        method: "POST",
        credentials: "omit",
        keepalive: true,
      }),
    );

    const sentBody = JSON.parse(fetchSpy.mock.calls[0][1].body);
    expect(sentBody.message).not.toContain("hidden-value");
    expect(sentBody.message).not.toContain("alice@school.edu");
    expect(sentBody.message).toContain("[REDACTED]");
    expect(sentBody.route).toBe("/dashboard");
    expect(sentBody.stack).toBeUndefined();
  });

  it("transmits sanitized unquoted password assignments instead of dropping them", () => {
    const fetchSpy = vi.fn().mockResolvedValue({ ok: true });
    vi.stubGlobal("fetch", fetchSpy);
    const config = {
      enabled: true,
      endpoint: "http://127.0.0.1:5174/__telemetry",
      sampleRate: 1,
      release: "test",
    };

    const event = reportClientError(new Error("Request failed password=fixture-secret"), {
      config,
      route: "/login",
    });

    expect(event).not.toBeNull();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const sentBody = JSON.parse(fetchSpy.mock.calls[0][1].body);
    expect(sentBody.message).toBe("Request failed password=[REDACTED]");
  });

  it("applies standard INP interaction outlier selection", () => {
    const interactions = new Map();
    for (let i = 1; i <= 99; i += 1) {
      interactions.set(i, 48);
    }
    interactions.set(100, 600);
    expect(computeInpFromInteractions(interactions)).toBe(48);
    expect(computeInpFromInteractions(new Map([[1, 220]]))).toBe(220);
    expect(computeInpFromInteractions(new Map())).toBeNull();
  });

  it("reuses initTelemetry session sampling decision for boundary errors", () => {
    vi.stubEnv("VITE_TELEMETRY_ENABLED", "true");
    const dispose = initTelemetry({
      config: { enabled: true, endpoint: "", sampleRate: 0.5, release: "" },
      random: () => 0.9,
    });
    expect(reportClientError(new Error("Should be skipped"))).toBeNull();
    expect(getTelemetryBuffer()).toHaveLength(0);
    dispose();
    vi.unstubAllEnvs();
  });

  it("uses CLS session windows and updates CLS/INP across visibility cycles", () => {
    const observers = {};
    class MockPerformanceObserver {
      constructor(cb) {
        this.cb = cb;
      }
      observe({ type }) {
        observers[type] = this.cb;
      }
      disconnect() {}
    }
    vi.stubGlobal("PerformanceObserver", MockPerformanceObserver);
    window.history.replaceState({}, "", "/login");

    const onEvent = vi.fn();
    const dispose = initTelemetry({
      config: { enabled: true, endpoint: "", sampleRate: 1, release: "1.0.0" },
      onEvent,
    });

    // Simulate client-side route change before deferred flush
    window.history.replaceState({}, "", "/dashboard");

    // Two separated shifts of 0.06 (10s apart) -> max session window is 0.06, not 0.12
    observers["layout-shift"]({
      getEntries: () => [
        { startTime: 1000, value: 0.06, hadRecentInput: false },
        { startTime: 11000, value: 0.06, hadRecentInput: false },
      ],
    });
    observers.event({
      getEntries: () => [{ interactionId: 1, duration: 48 }],
    });

    Object.defineProperty(document, "visibilityState", {
      value: "hidden",
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));

    const firstCls = onEvent.mock.calls.map(([e]) => e).filter((e) => e.name === "CLS");
    expect(firstCls.at(-1)).toMatchObject({ value: 0.06, route: "/login" });

    // Return to visible and experience a larger burst + slower interaction
    observers["layout-shift"]({
      getEntries: () => [{ startTime: 11200, value: 0.05, hadRecentInput: false }],
    });
    observers.event({
      getEntries: () => [{ interactionId: 2, duration: 240 }],
    });
    window.dispatchEvent(new Event("pagehide"));

    const clsEvents = onEvent.mock.calls.map(([e]) => e).filter((e) => e.name === "CLS");
    const inpEvents = onEvent.mock.calls.map(([e]) => e).filter((e) => e.name === "INP");
    expect(clsEvents.at(-1)).toMatchObject({ value: 0.11, route: "/login" });
    expect(inpEvents.at(-1)).toMatchObject({ value: 240, route: "/login" });

    dispose();
  });

  it("skips listeners when disabled and respects sampling", () => {
    const addSpy = vi.spyOn(window, "addEventListener");
    const disposeDisabled = initTelemetry({
      config: { enabled: false, endpoint: "", sampleRate: 0, release: "" },
    });
    disposeDisabled();
    expect(addSpy).not.toHaveBeenCalled();

    const disposeUnsampled = initTelemetry({
      config: { enabled: true, endpoint: "", sampleRate: 0.5, release: "" },
      random: () => 0.9,
    });
    disposeUnsampled();
    expect(addSpy).not.toHaveBeenCalled();
  });

  it("registers and cleans up global error listeners when enabled", () => {
    const onEvent = vi.fn();
    const dispose = initTelemetry({
      config: { enabled: true, endpoint: "", sampleRate: 1, release: "1.0.0" },
      onEvent,
    });

    window.dispatchEvent(new ErrorEvent("error", { message: "Crash for user@test.edu" }));
    expect(onEvent).toHaveBeenCalled();
    const errorCall = onEvent.mock.calls.find(([evt]) => evt.type === "client_error");
    expect(errorCall).toBeTruthy();
    expect(errorCall[0].message).toBe("Crash for [REDACTED_EMAIL]");

    dispose();
  });
});
