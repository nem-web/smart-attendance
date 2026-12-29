// Browser side of a push subscription. Kept free of imports so that the API
// client can use it when a session ends.

export const isPushSupported = () =>
  "serviceWorker" in navigator &&
  "PushManager" in window &&
  "Notification" in window;

export async function getBrowserPushSubscription() {
  const registration = await navigator.serviceWorker.getRegistration();
  return (await registration?.pushManager?.getSubscription()) ?? null;
}

// Needs no server call: the push service then reports the endpoint as gone,
// and the server deletes it on the next delivery
export async function removeBrowserPushSubscription() {
  if (!("serviceWorker" in navigator)) return;
  try {
    const subscription = await getBrowserPushSubscription();
    await subscription?.unsubscribe();
  } catch (error) {
    console.error("Failed to remove the push subscription:", error);
  }
}
