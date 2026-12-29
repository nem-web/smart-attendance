import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  deletePushSubscription,
  getPushPublicKey,
  savePushSubscription,
} from "../../api/notifications";
import { disablePush, enablePush, loadPush } from "../notificationService";
import { removeBrowserPushSubscription } from "../pushSubscription";

vi.mock("../../api/notifications", () => ({
  getPushPublicKey: vi.fn(),
  savePushSubscription: vi.fn(),
  deletePushSubscription: vi.fn(),
}));

const endpoint = "https://fcm.googleapis.com/fcm/send/browser-1";
const subscription = {
  endpoint,
  toJSON: () => ({ endpoint }),
  unsubscribe: vi.fn(),
};
const pushManager = { getSubscription: vi.fn(), subscribe: vi.fn() };

const stubNotification = (permission, answer = permission) =>
  vi.stubGlobal("Notification", {
    permission,
    requestPermission: vi.fn().mockResolvedValue(answer),
  });

describe("web push subscription", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    const registration = { pushManager };
    Object.defineProperty(navigator, "serviceWorker", {
      configurable: true,
      value: {
        ready: Promise.resolve(registration),
        getRegistration: async () => registration,
      },
    });
    vi.stubGlobal("PushManager", class {});
    stubNotification("default", "granted");
    pushManager.getSubscription.mockResolvedValue(null);
    pushManager.subscribe.mockResolvedValue(subscription);
    getPushPublicKey.mockResolvedValue("AQID");
    savePushSubscription.mockResolvedValue();
  });

  afterEach(() => {
    delete navigator.serviceWorker;
    vi.unstubAllGlobals();
  });

  it("reports an unsupported browser", async () => {
    delete navigator.serviceWorker;
    expect(await loadPush()).toEqual({ state: "unsupported" });
  });

  it("reports denied permission without asking the server", async () => {
    stubNotification("denied");
    expect(await loadPush()).toEqual({ state: "denied" });
    expect(getPushPublicKey).not.toHaveBeenCalled();
  });

  it("is unavailable when the server has no keys", async () => {
    vi.spyOn(console, "error").mockImplementationOnce(() => {});
    getPushPublicKey.mockRejectedValue(new Error("503"));
    expect(await loadPush()).toEqual({ state: "unavailable" });
  });

  it("subscribes only when asked to", async () => {
    expect(await loadPush()).toEqual({ state: "off", publicKey: "AQID" });
    expect(pushManager.subscribe).not.toHaveBeenCalled();

    await enablePush("AQID");

    expect(pushManager.subscribe).toHaveBeenCalledWith({
      userVisibleOnly: true,
      applicationServerKey: new Uint8Array([1, 2, 3]),
    });
    expect(savePushSubscription).toHaveBeenCalledWith({ endpoint });
  });

  it("does not subscribe when permission is refused", async () => {
    stubNotification("default", "denied");
    await enablePush("AQID");
    expect(pushManager.subscribe).not.toHaveBeenCalled();
  });

  it("drops the subscription the server could not save", async () => {
    savePushSubscription.mockRejectedValue(new Error("offline"));
    await expect(enablePush("AQID")).rejects.toThrow("offline");
    expect(subscription.unsubscribe).toHaveBeenCalled();
  });

  it("removes the subscription from the server and the browser", async () => {
    pushManager.getSubscription.mockResolvedValue(subscription);
    await disablePush();
    expect(deletePushSubscription).toHaveBeenCalledWith(endpoint);
    expect(subscription.unsubscribe).toHaveBeenCalled();
  });

  it("removes the browser subscription when a session ends", async () => {
    pushManager.getSubscription.mockResolvedValue(subscription);
    await removeBrowserPushSubscription();
    expect(subscription.unsubscribe).toHaveBeenCalled();
    expect(deletePushSubscription).not.toHaveBeenCalled();
  });
});
