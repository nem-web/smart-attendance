import axios from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { updateOfflineSession } from "../../utils/offlineStorage";
import api from "../axiosClient";

vi.mock("../../utils/offlineStorage", () => ({ updateOfflineSession: vi.fn() }));

describe("token refresh", () => {
  let validToken;
  let sent;
  let refresh;

  /** A backend that accepts one access token. */
  const adapter = async (config) => {
    const authorization = config.headers.Authorization;
    sent.push([config.url, authorization]);
    await config.hold;
    const status = authorization === `Bearer ${validToken}` ? 200 : 401;
    const response = { status, data: {}, headers: {}, config };
    if (status === 200) return response;
    throw Object.assign(new Error("401"), { config, response });
  };

  beforeEach(() => {
    sent = [];
    validToken = "new";
    localStorage.clear();
    localStorage.setItem("token", "old");
    localStorage.setItem("refresh_token", "refresh-1");
    localStorage.setItem("device_uuid", "device");
    api.defaults.adapter = adapter;
    updateOfflineSession.mockClear();
    vi.spyOn(axios, "post").mockImplementation(
      () => new Promise((resolve, reject) => (refresh = { resolve, reject }))
    );
    vi.stubGlobal("location", { href: "/dashboard" });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  const refreshStarted = () => vi.waitFor(() => expect(axios.post).toHaveBeenCalled());
  const revoke = () => refresh.reject({ response: { status: 401 } });
  const succeed = () =>
    refresh.resolve({ data: { token: "new", refresh_token: "refresh-2" } });

  it("shares one refresh and retries every request with the new token", async () => {
    const requests = Promise.all([api.get("/a"), api.get("/b"), api.get("/c")]);
    await refreshStarted();
    succeed();
    await requests;

    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(axios.post.mock.calls[0][1]).toEqual({ refresh_token: "refresh-1" });
    expect(sent.slice(3)).toEqual([
      ["/a", "Bearer new"],
      ["/b", "Bearer new"],
      ["/c", "Bearer new"],
    ]);
    expect(localStorage.getItem("refresh_token")).toBe("refresh-2");
  });

  it("does not refresh again for a slow request with the old token", async () => {
    let answer;
    const slow = api.get("/slow", { hold: new Promise((resolve) => (answer = resolve)) });
    const fast = api.get("/fast");
    await refreshStarted();
    succeed();
    await fast;

    answer();
    await slow;
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(sent.at(-1)).toEqual(["/slow", "Bearer new"]);
  });

  it("can refresh again when the next token expires", async () => {
    const first = api.get("/a");
    await refreshStarted();
    succeed();
    await first;

    validToken = "newest";
    const second = api.get("/a");
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(2));
    refresh.resolve({ data: { token: "newest" } });
    await second;
    expect(axios.post.mock.calls[1][1]).toEqual({ refresh_token: "refresh-2" });
  });

  it("logs out once when the shared refresh fails", async () => {
    const requests = Promise.allSettled([api.get("/a"), api.get("/b")]);
    await refreshStarted();
    revoke();

    for (const { reason } of await requests) expect(reason.response.status).toBe(401);
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(updateOfflineSession).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem("token")).toBeNull();
    expect(localStorage.getItem("device_uuid")).toBe("device");
    expect(window.location.href).toBe("/login");
  });

  it.each([
    ["succeeds", () => succeed()],
    ["fails", () => revoke()],
  ])("keeps a new login when the old refresh %s", async (_name, finish) => {
    const request = api.get("/a").catch(() => {});
    await refreshStarted();
    localStorage.setItem("token", "other");
    localStorage.setItem("refresh_token", "other-refresh");
    finish();
    await request;

    expect(localStorage.getItem("token")).toBe("other");
    expect(localStorage.getItem("refresh_token")).toBe("other-refresh");
    expect(window.location.href).toBe("/dashboard");
  });

  it("stays signed in and tries again later when the refresh gets no answer", async () => {
    const request = api.get("/a").catch((error) => error.response.status);
    await refreshStarted();
    expect(axios.post.mock.calls[0][2].timeout).toBeGreaterThan(0);
    refresh.reject(new Error("timeout"));
    expect(await request).toBe(401);
    expect(localStorage.getItem("refresh_token")).toBe("refresh-1");
    expect(window.location.href).toBe("/dashboard");

    const retry = api.get("/a");
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(2));
    succeed();
    await retry;
  });

  it("waits for another tab and uses its new token", async () => {
    const locks = {
      request: vi.fn(async (_name, task) => {
        localStorage.setItem("token", "new");
        localStorage.setItem("refresh_token", "refresh-2");
        return task();
      }),
    };
    vi.stubGlobal("navigator", { locks, onLine: true });

    await api.get("/a");
    expect(locks.request).toHaveBeenCalledTimes(1);
    expect(axios.post).not.toHaveBeenCalled();
    expect(sent.at(-1)).toEqual(["/a", "Bearer new"]);
  });
});
