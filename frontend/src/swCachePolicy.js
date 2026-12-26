// Cache policy for API responses handled by the service worker.
//
// Workbox keys cached responses by URL only, so a response fetched with one
// account's bearer token could be replayed for a different account signing in
// on the same browser. To keep account changes from ever reading a previous
// user's data, the service worker caches nothing by default: a request is
// cacheable only when it is an unauthenticated, non-credentialed GET to an
// explicitly public, non-personal endpoint below.

export const PUBLIC_API_CACHE_NAME = 'public-api-cache-v1'

// Cache written by the previous service worker, which stored every API GET
// (including authenticated ones) under its URL. It must be purged on
// activation and never read again.
export const LEGACY_API_CACHE_NAMES = ['api-cache']

// Explicitly public, non-personal API paths, relative to the API base.
// `/health` returns only a status and timestamp. `/health/detailed` is
// deliberately excluded because it exposes database and host metrics.
export const PUBLIC_API_PATHS = ['/health']

function headerValue(request, name) {
  const headers = request?.headers
  if (!headers) return null
  if (typeof headers.get === 'function') return headers.get(name)
  return headers[name] ?? headers[name.toLowerCase()] ?? null
}

export function isCacheablePublicApiRequest({ url, request, apiUrl }) {
  if (!url || !apiUrl) return false
  if ((request?.method ?? 'GET') !== 'GET') return false

  // Anything carrying credentials can return per-user data: a bearer token in
  // the Authorization header, or cookies sent with credentials: 'include'
  // (the axios client uses withCredentials). Neither may enter the cache.
  if (headerValue(request, 'authorization')) return false
  if (request?.credentials === 'include') return false

  let base
  try {
    base = new URL(apiUrl)
  } catch {
    return false
  }

  // Same origin, not a string prefix: a prefix check would also match a
  // look-alike host such as <api-host>.example.com.
  if (url.origin !== base.origin) return false

  const basePath = base.pathname.replace(/\/+$/, '')
  return PUBLIC_API_PATHS.some(
    (path) => url.pathname === path || url.pathname === `${basePath}${path}`,
  )
}

// The exact matcher registered with Workbox in sw.js, exported so tests
// exercise the registered route predicate, not only the policy helper.
export function createPublicApiRouteMatcher(apiUrl) {
  return ({ url, request }) =>
    isCacheablePublicApiRequest({ url, request, apiUrl })
}

export async function purgeLegacyApiCaches(cacheStorage = globalThis.caches) {
  if (!cacheStorage) return []
  const deleted = []
  for (const name of LEGACY_API_CACHE_NAMES) {
    if (await cacheStorage.delete(name)) deleted.push(name)
  }
  return deleted
}
