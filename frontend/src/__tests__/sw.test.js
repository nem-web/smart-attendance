import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import {
  getOfflineAttendanceCount,
  saveOfflineAttendance,
  updateOfflineSession,
} from "../utils/offlineStorage";

// IndexedDB in memory: database name -> key -> value
const databases = vi.hoisted(() => new Map());

vi.mock("workbox-precaching", () => ({
  cleanupOutdatedCaches: vi.fn(),
  precacheAndRoute: vi.fn(),
}));
vi.mock("workbox-routing", () => ({ registerRoute: vi.fn() }));
vi.mock("workbox-strategies", () => ({ NetworkFirst: vi.fn() }));
vi.mock("workbox-expiration", () => ({ ExpirationPlugin: vi.fn() }));
vi.mock("workbox-cacheable-response", () => ({ CacheableResponsePlugin: vi.fn() }));
vi.mock("idb", () => ({
  openDB: async (name) => {
    if (!databases.has(name)) databases.set(name, new Map());
    const store = databases.get(name);
    return {
      add: async (_store, value) => {
        const id = store.size + 1;
        store.set(id, { ...value, id });
      },
      put: async (_store, value, key) => store.set(key, value),
      get: async (_store, key) => store.get(key),
      getAll: async () => [...store.values()],
      delete: async (_store, key) => store.delete(key),
    };
  },
}));

const tokenFor = (userId, version = 1) =>
  `header.${btoa(JSON.stringify({ user_id: userId, version }))}.signature`;

const login = (token) => {
  localStorage.setItem("token", token);
  return updateOfflineSession();
};

const logout = () => {
  localStorage.removeItem("token");
  return updateOfflineSession();
};

const attendance = {
  subject_id: "subject-1",
  date: "2026-01-02",
  present_students: ["a"],
  absent_students: [],
};

describe("offline attendance sync", () => {
  const listeners = {};
  const sync = async () => {
    fetch.mockClear();
    let finished;
    listeners.sync({ tag: "sync-attendance", waitUntil: (work) => (finished = work) });
    await finished;
    return fetch.mock.calls.map(([, { headers, body }]) => ({
      token: headers.Authorization,
      ...JSON.parse(body),
    }));
  };
  const queued = () => databases.get("attendance-db");

  beforeAll(async () => {
    vi.stubEnv("TZ", "Asia/Kolkata");
    vi.spyOn(self, "addEventListener").mockImplementation((type, listener) => {
      listeners[type] = listener;
    });
    vi.stubGlobal("clients", { matchAll: async () => [] });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true }));
    await import("../sw.js");
  });

  beforeEach(() => {
    databases.clear();
    databases.set("attendance-db", new Map());
    localStorage.clear();
  });

  afterAll(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it("sends the day attendance was taken, not the day it is synced", async () => {
    const token = tokenFor("teacher-a");
    await login(token);
    await saveOfflineAttendance(attendance);
    // Saved by an older version: a token, no owner and no date.
    // This is 01:30 on 5 January in India.
    queued().set(2, {
      ...attendance,
      id: 2,
      token,
      date: undefined,
      timestamp: Date.parse("2026-01-04T20:00:00Z"),
    });

    expect((await sync()).map(({ date }) => date)).toEqual(["2026-01-02", "2026-01-05"]);
    expect(queued().size).toBe(0);
  });

  it("sends nothing after logout, and sends it when the same account returns", async () => {
    await login(tokenFor("teacher-a", 1));
    await saveOfflineAttendance(attendance);
    expect(JSON.stringify([...queued().values()])).not.toContain("signature");

    await logout();
    expect(await sync()).toEqual([]);
    expect(queued().size).toBe(1);

    const newToken = tokenFor("teacher-a", 2);
    await login(newToken);
    expect(await sync()).toEqual([{ ...attendance, token: `Bearer ${newToken}` }]);
    expect(queued().size).toBe(0);
  });

  it("still protects QR check-ins when a confirmation is synced later", async () => {
    await login(tokenFor("teacher-a"));
    await saveOfflineAttendance({ ...attendance, preserve_existing_present: true });
    expect((await sync())[0].preserve_existing_present).toBe(true);
  });

  it("keeps another account's attendance out of the sync and the count", async () => {
    const tokenA = tokenFor("teacher-a");
    const tokenB = tokenFor("teacher-b");
    await login(tokenA);
    await saveOfflineAttendance(attendance);
    // Saved by an older version
    queued().set(2, { ...attendance, id: 2, token: tokenA });

    await login(tokenB); // without a logout first
    expect(await getOfflineAttendanceCount()).toBe(0);
    await saveOfflineAttendance({ ...attendance, subject_id: "subject-b" });
    expect(await getOfflineAttendanceCount()).toBe(1);

    expect(await sync()).toEqual([
      { ...attendance, subject_id: "subject-b", token: `Bearer ${tokenB}` },
    ]);
    expect([...queued().keys()]).toEqual([1, 2]);
  });

  it("stops when the user logs out during a sync", async () => {
    await login(tokenFor("teacher-a"));
    await saveOfflineAttendance(attendance);
    await saveOfflineAttendance(attendance);
    fetch.mockImplementationOnce(async () => {
      await logout();
      return { ok: true };
    });

    expect(await sync()).toHaveLength(1);
    expect(queued().size).toBe(1);
  });

  it("does not send an item twice when two syncs overlap", async () => {
    await login(tokenFor("teacher-a"));
    await saveOfflineAttendance(attendance);
    fetch.mockClear();

    const syncs = [];
    listeners.sync({ tag: "sync-attendance", waitUntil: (work) => syncs.push(work) });
    listeners.message({ data: { type: "SYNC_NOW" }, waitUntil: (work) => syncs.push(work) });
    await Promise.all(syncs);

    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("does not save attendance without a signed-in account", async () => {
    await expect(saveOfflineAttendance(attendance)).rejects.toThrow("Sign in");
    expect(queued().size).toBe(0);
  });
});
