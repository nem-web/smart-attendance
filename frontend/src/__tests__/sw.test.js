import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";

const queue = vi.hoisted(() => new Map());

vi.mock("workbox-precaching", () => ({
  cleanupOutdatedCaches: vi.fn(),
  precacheAndRoute: vi.fn(),
}));
vi.mock("workbox-routing", () => ({ registerRoute: vi.fn() }));
vi.mock("workbox-strategies", () => ({ NetworkFirst: vi.fn() }));
vi.mock("workbox-expiration", () => ({ ExpirationPlugin: vi.fn() }));
vi.mock("workbox-cacheable-response", () => ({ CacheableResponsePlugin: vi.fn() }));
vi.mock("idb", () => ({
  openDB: async () => ({
    transaction: () => ({
      done: Promise.resolve(),
      objectStore: () => ({
        getAll: async () => [...queue.values()],
        delete: async (id) => queue.delete(id),
      }),
    }),
  }),
}));

describe("offline attendance sync", () => {
  const listeners = {};

  beforeAll(async () => {
    vi.stubEnv("TZ", "Asia/Kolkata");
    vi.spyOn(self, "addEventListener").mockImplementation((type, listener) => {
      listeners[type] = listener;
    });
    vi.stubGlobal("clients", { matchAll: async () => [] });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true }));
    await import("../sw.js");
  });

  afterAll(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it("sends the day attendance was taken, not the day it is synced", async () => {
    const item = { subject_id: "subject-1", present_students: ["a"], absent_students: [] };
    queue.set(1, { ...item, id: 1, date: "2026-01-02", timestamp: Date.now() });
    // Saved by an older version: no date. This is 01:30 on 5 January in India.
    queue.set(2, { ...item, id: 2, timestamp: Date.parse("2026-01-04T20:00:00Z") });

    let finished;
    listeners.sync({ tag: "sync-attendance", waitUntil: (work) => (finished = work) });
    await finished;

    const bodies = fetch.mock.calls.map(([, options]) => JSON.parse(options.body));
    expect(bodies).toEqual([
      { ...item, date: "2026-01-02" },
      { ...item, date: "2026-01-05" },
    ]);
    expect(queue.size).toBe(0);
  });
});
