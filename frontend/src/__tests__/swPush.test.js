import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("workbox-precaching", () => ({
  cleanupOutdatedCaches: vi.fn(),
  precacheAndRoute: vi.fn(),
}));
vi.mock("workbox-routing", () => ({ registerRoute: vi.fn() }));
vi.mock("workbox-strategies", () => ({ NetworkFirst: vi.fn() }));
vi.mock("workbox-expiration", () => ({ ExpirationPlugin: vi.fn() }));
vi.mock("workbox-cacheable-response", () => ({ CacheableResponsePlugin: vi.fn() }));

describe("service worker push", () => {
  const listeners = {};
  const showNotification = vi.fn();
  const matchAll = vi.fn();
  const openWindow = vi.fn();

  const dispatch = async (type, event) => {
    let finished;
    listeners[type]({ ...event, waitUntil: (work) => (finished = work) });
    await finished;
  };

  beforeAll(async () => {
    vi.spyOn(self, "addEventListener").mockImplementation((type, listener) => {
      listeners[type] = listener;
    });
    vi.stubGlobal("registration", { showNotification });
    vi.stubGlobal("clients", { matchAll, openWindow });
    await import("../sw.js");
  });

  beforeEach(() => vi.clearAllMocks());

  afterAll(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("shows the pushed message", async () => {
    const message = { title: "Exam alert", body: "Open the app." };
    await dispatch("push", { data: { json: () => message } });

    expect(showNotification).toHaveBeenCalledWith(
      "Exam alert",
      expect.objectContaining({ body: "Open the app." })
    );
  });

  it("still shows a notification for an unreadable push", async () => {
    const json = () => {
      throw new SyntaxError("not JSON");
    };
    await dispatch("push", { data: { json } });

    expect(showNotification).toHaveBeenCalledWith("Smart Attendance", expect.anything());
  });

  it("focuses the open app on click", async () => {
    const focus = vi.fn();
    const close = vi.fn();
    matchAll.mockResolvedValue([{ focus }]);
    await dispatch("notificationclick", { notification: { close } });

    expect(close).toHaveBeenCalled();
    expect(focus).toHaveBeenCalled();
    expect(openWindow).not.toHaveBeenCalled();
  });

  it("opens the app on click when it is closed", async () => {
    matchAll.mockResolvedValue([]);
    await dispatch("notificationclick", { notification: { close: vi.fn() } });

    expect(openWindow).toHaveBeenCalledWith("/");
  });
});
