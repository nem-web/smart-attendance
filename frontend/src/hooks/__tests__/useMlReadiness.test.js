import { act, renderHook } from "@testing-library/react";
import axios from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  buildReadinessUrl,
  computeBackoffDelay,
  parseReadinessResponse,
  useMlReadiness,
} from "../useMlReadiness";

vi.mock("axios", () => ({
  default: {
    get: vi.fn(),
  },
}));

describe("useMlReadiness helpers", () => {
  it("builds canonical /health/ready URLs and rejects invalid values", () => {
    expect(buildReadinessUrl("https://ml.example.com")).toBe(
      "https://ml.example.com/health/ready",
    );
    expect(buildReadinessUrl("https://ml.example.com///")).toBe(
      "https://ml.example.com/health/ready",
    );
    expect(buildReadinessUrl("http://localhost:8001/prefix/")).toBe(
      "http://localhost:8001/prefix/health/ready",
    );
    expect(buildReadinessUrl("")).toBe("");
    expect(buildReadinessUrl(undefined)).toBe("");
    expect(buildReadinessUrl("ftp://ml.example.com")).toBe("");
  });

  it("never treats unexpected HTTP 200 root payloads as ready", () => {
    expect(parseReadinessResponse(200, { status: "running" })).toEqual({
      status: "retrying",
      phase: "unexpected",
      terminal: false,
    });
    expect(parseReadinessResponse(200, "<html>ok</html>")).toEqual({
      status: "retrying",
      phase: "unexpected",
      terminal: false,
    });
    expect(
      parseReadinessResponse(200, { status: "ready", ready: true, phase: "ready" }),
    ).toEqual({
      status: "ready",
      phase: "ready",
      terminal: false,
    });
  });

  it("distinguishes warming_up from terminal failed readiness", () => {
    expect(parseReadinessResponse(503, { ready: false, phase: "warming_up" })).toEqual({
      status: "warming-up",
      phase: "warming_up",
      terminal: false,
    });
    expect(parseReadinessResponse(503, { ready: false, phase: "starting" })).toEqual({
      status: "warming-up",
      phase: "starting",
      terminal: false,
    });
    expect(parseReadinessResponse(503, { ready: false, phase: "failed" })).toEqual({
      status: "unavailable",
      phase: "failed",
      terminal: true,
    });
  });

  it("caps exponential backoff delays", () => {
    expect(
      computeBackoffDelay(0, { initialBackoffMs: 1000, backoffFactor: 2, maxBackoffMs: 5000 }),
    ).toBe(1000);
    expect(
      computeBackoffDelay(1, { initialBackoffMs: 1000, backoffFactor: 2, maxBackoffMs: 5000 }),
    ).toBe(2000);
    expect(
      computeBackoffDelay(5, { initialBackoffMs: 1000, backoffFactor: 2, maxBackoffMs: 5000 }),
    ).toBe(5000);
  });
});

describe("useMlReadiness polling and backoff", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    axios.get.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it("polls /health/ready from warming-up to ready with backoff", async () => {
    axios.get
      .mockResolvedValueOnce({
        status: 503,
        data: { status: "not_ready", ready: false, phase: "warming_up" },
      })
      .mockResolvedValueOnce({
        status: 200,
        data: { status: "ready", ready: true, phase: "ready" },
      });

    const { result } = renderHook(() =>
      useMlReadiness({
        baseUrl: "http://127.0.0.1:8001",
        initialBackoffMs: 1000,
        backoffFactor: 2,
        maxBackoffMs: 4000,
        maxRetries: 4,
        readyPollIntervalMs: 60000,
      }),
    );

    expect(result.current.status).toBe("checking");
    expect(result.current.isReady).toBe(false);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(axios.get).toHaveBeenCalledTimes(1);
    expect(axios.get).toHaveBeenCalledWith(
      "http://127.0.0.1:8001/health/ready",
      expect.objectContaining({ withCredentials: false }),
    );
    expect(result.current.status).toBe("warming-up");
    expect(result.current.isReady).toBe(false);
    expect(result.current.attempt).toBe(1);
    expect(result.current.nextRetryInMs).toBe(1000);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    expect(axios.get).toHaveBeenCalledTimes(2);
    expect(result.current.status).toBe("ready");
    expect(result.current.isReady).toBe(true);
    expect(result.current.attempt).toBe(0);
  });

  it("stops retrying after maxRetries and supports manual retry", async () => {
    axios.get
      .mockRejectedValueOnce(new Error("Network error"))
      .mockRejectedValueOnce(new Error("Network error"))
      .mockResolvedValueOnce({
        status: 200,
        data: { status: "ready", ready: true, phase: "ready" },
      });

    const { result } = renderHook(() =>
      useMlReadiness({
        baseUrl: "http://127.0.0.1:8001",
        initialBackoffMs: 500,
        backoffFactor: 2,
        maxBackoffMs: 2000,
        maxRetries: 2,
      }),
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.status).toBe("retrying");
    expect(result.current.attempt).toBe(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(result.current.status).toBe("unavailable");
    expect(result.current.phase).toBe("unreachable");
    expect(axios.get).toHaveBeenCalledTimes(2);

    // No further automatic retries after maxRetries
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(axios.get).toHaveBeenCalledTimes(2);

    // Manual retry recovers
    await act(async () => {
      result.current.retry();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(axios.get).toHaveBeenCalledTimes(3);
    expect(result.current.status).toBe("ready");
    expect(result.current.isReady).toBe(true);
  });

  it("transitions immediately to unavailable when backend reports phase=failed", async () => {
    axios.get.mockResolvedValueOnce({
      status: 503,
      data: { status: "not_ready", ready: false, phase: "failed" },
    });

    const { result } = renderHook(() =>
      useMlReadiness({
        baseUrl: "http://127.0.0.1:8001",
        initialBackoffMs: 500,
        maxRetries: 5,
      }),
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(result.current.status).toBe("unavailable");
    expect(result.current.phase).toBe("failed");
    expect(result.current.isReady).toBe(false);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(axios.get).toHaveBeenCalledTimes(1);
  });
});
