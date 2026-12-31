// frontend/src/sw.js
import { cleanupOutdatedCaches, precacheAndRoute } from 'workbox-precaching'
import { registerRoute } from 'workbox-routing'
import { NetworkFirst } from 'workbox-strategies'
import { ExpirationPlugin } from 'workbox-expiration'
import { CacheableResponsePlugin } from 'workbox-cacheable-response'
import {
  PUBLIC_API_CACHE_NAME,
  createPublicApiRouteMatcher,
  purgeLegacyApiCaches,
} from './swCachePolicy'
import { toLocalDate } from './utils/localDate'
import {
  deleteOfflineAttendance,
  getAllOfflineAttendance,
  getAttendanceOwner,
  getOfflineSession,
} from './utils/offlineStorage'

cleanupOutdatedCaches()

precacheAndRoute(self.__WB_MANIFEST)

// Try to use the API URL from environment variables if available, otherwise fallback
const apiUrl = import.meta.env.VITE_API_URL || 'https://smart-attendance-api-i87a.onrender.com';

// Only explicitly public, non-personal API responses are cached. Authenticated
// or credentialed requests bypass the cache entirely, because Workbox keys
// entries by URL and cannot partition them by account: a cached profile or
// analytics response would otherwise be readable after an account change on
// the same browser. See swCachePolicy.js.
const publicApiCacheHandler = new NetworkFirst({
  cacheName: PUBLIC_API_CACHE_NAME,
  plugins: [
    new ExpirationPlugin({
      maxEntries: 50,
      maxAgeSeconds: 60 * 60, // 1 hour
    }),
    new CacheableResponsePlugin({
      statuses: [0, 200]
    })
  ]
})

registerRoute(
  createPublicApiRouteMatcher(apiUrl),
  publicApiCacheHandler,
  'GET'
)

// The previous service worker cached authenticated API responses in
// 'api-cache'. Activate immediately instead of waiting for every controlled
// tab to close, purge that store, then claim clients, so the old worker
// cannot keep serving a previous account's responses during the upgrade.
self.addEventListener('install', () => {
  self.skipWaiting()
})

self.addEventListener('activate', (event) => {
  event.waitUntil(purgeLegacyApiCaches().then(() => self.clients.claim()))
})

// Background Sync Logic
self.addEventListener('sync', (event) => {
  if (event.tag === 'sync-attendance') {
    event.waitUntil(syncAttendance());
  }
});

// One run at a time, so an item is not sent twice
let lastSync = Promise.resolve();
function syncAttendance() {
  lastSync = lastSync.catch(() => {}).then(sendQueuedAttendance);
  return lastSync;
}

async function sendQueuedAttendance() {
  for (const item of await getAllOfflineAttendance()) {
    try {
      // Read again for every item: the user may log out while this runs
      const session = await getOfflineSession();
      if (!session) return;
      if (getAttendanceOwner(item) !== session.owner) continue;

      const response = await fetch(`${apiUrl}/api/attendance/confirm`, {
        method: 'POST', // Ensure POST
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${session.token}`
        },
        body: JSON.stringify({
          subject_id: item.subject_id,
          // Items saved by older versions have no date, so use the day they were saved
          date: item.date || toLocalDate(new Date(item.timestamp)),
          present_students: item.present_students,
          absent_students: item.absent_students,
          ...(item.preserve_existing_present && { preserve_existing_present: true })
        })
      });

      if (response.ok) {
        await deleteOfflineAttendance(item.id);

        // Notify clients about successful sync
        const clients = await self.clients.matchAll();
        clients.forEach(client => {
          client.postMessage({
            type: 'SYNC_COMPLETED',
            id: item.id
          });
        });
      }
    } catch (error) {
      console.error('Background sync failed for item', item.id, error);
    }
  }
}

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') {
    self.skipWaiting()
  }
  if (event.data && event.data.type === 'SYNC_NOW') {
    event.waitUntil(syncAttendance());
  }
})

// Server-sent reminders
self.addEventListener('push', (event) => {
  let message = {}
  try {
    message = event.data?.json() ?? {}
  } catch {
    // Every push must show a notification, so fall back to the default text
  }
  event.waitUntil(
    self.registration.showNotification(message.title || 'Smart Attendance', {
      body: message.body,
      icon: '/icon-192.png',
      badge: '/icon-192.png',
    })
  )
})

// Always opens the app itself, where the normal login applies
self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  event.waitUntil(
    self.clients
      .matchAll({ type: 'window', includeUncontrolled: true })
      .then(([client]) => (client ? client.focus() : self.clients.openWindow('/')))
  )
})
