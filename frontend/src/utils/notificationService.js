
// frontend/src/utils/notificationService.js
import {
  deletePushSubscription,
  getPushPublicKey,
  savePushSubscription,
} from "../api/notifications";
import { getBrowserPushSubscription, isPushSupported } from "./pushSubscription";

/**
 * Requests notification permission from the browser.
 * returns Promise<boolean> - true if granted
 */
export async function requestNotificationPermission() {
  if (!("Notification" in window)) {
    console.warn("This browser does not support desktop notifications");
    return false;
  }

  let permission = Notification.permission;

  if (permission === "default") {
    permission = await Notification.requestPermission();
  }

  return permission === "granted";
}

/**
 * Ensures the service worker is ready and returns the registration.
 */
export async function getServiceWorkerRegistration() {
  if ("serviceWorker" in navigator) {
    try {
      const registration = await navigator.serviceWorker.ready;
      return registration;
    } catch (error) {
      console.error("Service Worker not ready:", error);
      return null;
    }
  }
  return null;
}

/**
 * Shows a system notification via the Service Worker.
 * This ensures notifications appear even if the app is in the background.
 */
export async function showSystemNotification(title, options = {}) {
  const granted = await requestNotificationPermission();
  
  if (!granted) {
    console.warn("Notification permission denied");
    return;
  }

  const registration = await getServiceWorkerRegistration();

  if (registration) {
    // Use Service Worker to show notification (System Level)
    try {
      await registration.showNotification(title, {
        icon: '/pwa-192x192.png',
        badge: '/pwa-192x192.png',
        vibrate: [200, 100, 200],
        ...options
      });
    } catch (e) {
      console.error("Failed to show SW notification:", e);
      // Fallback to standard API if SW fails
      new Notification(title, options);
    }
  } else {
    // Fallback if no SW support
    console.warn("No Service Worker found, falling back to standard Notification");
    new Notification(title, options);
  }
}

// The worker registers shortly after the first page load, so wait a moment
const waitForRegistration = () =>
  Promise.race([
    navigator.serviceWorker.ready,
    new Promise((resolve) => setTimeout(resolve, 5000)),
  ]);

const decodeKey = (key) =>
  Uint8Array.from(atob(key.replace(/-/g, "+").replace(/_/g, "/")), (char) =>
    char.charCodeAt(0),
  );

/**
 * State of server push for the opt-in control:
 * "on", "off", "denied", "unsupported" or "unavailable" (server not set up).
 */
export async function loadPush() {
  if (!isPushSupported()) return { state: "unsupported" };
  if (Notification.permission === "denied") return { state: "denied" };

  try {
    const registration = await waitForRegistration();
    if (!registration?.pushManager) return { state: "unsupported" };
    if (await registration.pushManager.getSubscription()) {
      return { state: "on" };
    }
    // Fetched before the click: Safari only subscribes right after one
    return { state: "off", publicKey: await getPushPublicKey() };
  } catch (error) {
    console.error("Failed to load push state:", error);
    return { state: "unavailable" };
  }
}

export async function enablePush(publicKey) {
  if (!(await requestNotificationPermission())) return;

  const registration = await navigator.serviceWorker.ready;
  const subscription = await registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: decodeKey(publicKey),
  });

  try {
    await savePushSubscription(subscription.toJSON());
  } catch (error) {
    await subscription.unsubscribe();
    throw error;
  }
}

export async function disablePush() {
  const subscription = await getBrowserPushSubscription();
  if (!subscription) return;

  try {
    await deletePushSubscription(subscription.endpoint);
  } finally {
    // Stops the pushes even if the server could not be reached
    await subscription.unsubscribe();
  }
}

/**
 * Check current permission state
 */
export function getNotificationPermissionState() {
    if (!("Notification" in window)) return "denied";
    return Notification.permission;
}
