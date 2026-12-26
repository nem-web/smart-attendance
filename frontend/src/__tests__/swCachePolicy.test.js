import { describe, expect, it } from 'vitest'
import {
  createPublicApiRouteMatcher,
  isCacheablePublicApiRequest,
  purgeLegacyApiCaches,
} from '../swCachePolicy'

const API_URL = 'https://smart-attendance-api-i87a.onrender.com'

function requestFor(path, { token, credentials = 'omit', method = 'GET' } = {}) {
  const headers = new Headers()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  return {
    url: new URL(`${API_URL}${path}`),
    request: { method, credentials, headers },
    apiUrl: API_URL,
  }
}

describe('isCacheablePublicApiRequest', () => {
  it('caches an unauthenticated public GET', () => {
    expect(isCacheablePublicApiRequest(requestFor('/health'))).toBe(true)
  })

  it('never caches an authenticated GET, even to a public path', () => {
    expect(
      isCacheablePublicApiRequest(requestFor('/health', { token: 'user-a' })),
    ).toBe(false)
  })

  it('never caches personal API GETs', () => {
    for (const path of [
      '/api/students/me/profile',
      '/api/analytics/dashboard-stats',
      '/api/auth/me',
      '/health/detailed',
    ]) {
      expect(
        isCacheablePublicApiRequest(requestFor(path, { token: 'user-a' })),
      ).toBe(false)
      // Not on the public allowlist, so still not cached without a token.
      expect(isCacheablePublicApiRequest(requestFor(path))).toBe(false)
    }
  })

  it('never caches credentialed requests that could carry cookies', () => {
    expect(
      isCacheablePublicApiRequest(
        requestFor('/health', { credentials: 'include' }),
      ),
    ).toBe(false)
  })

  it('never caches non-GET requests', () => {
    expect(
      isCacheablePublicApiRequest(requestFor('/health', { method: 'POST' })),
    ).toBe(false)
  })

  it('rejects look-alike origins that only share a URL prefix', () => {
    const spoofed = requestFor('/health')
    spoofed.url = new URL(
      'https://smart-attendance-api-i87a.onrender.com.example.com/health',
    )
    expect(isCacheablePublicApiRequest(spoofed)).toBe(false)
  })

  it('stores nothing an account change could read back', () => {
    // Simulate the URL-keyed cache the old route used: an entry is written
    // only when the policy allows it, and read back by URL alone.
    const cache = new Map()
    const fetchThroughServiceWorker = (path, token, body) => {
      const candidate = requestFor(path, { token })
      if (isCacheablePublicApiRequest(candidate)) {
        cache.set(candidate.url.href, body)
        return body
      }
      return cache.get(candidate.url.href) ?? body
    }

    const path = '/api/students/me/profile'
    expect(fetchThroughServiceWorker(path, 'user-a', 'A profile')).toBe(
      'A profile',
    )
    // Second account, same browser, same URL, network failing: the handler
    // must not serve the first account's response from cache.
    expect(fetchThroughServiceWorker(path, 'user-b', 'B profile')).toBe(
      'B profile',
    )
    expect(cache.size).toBe(0)
  })
})

describe('createPublicApiRouteMatcher (registered Workbox matcher)', () => {
  const matcher = createPublicApiRouteMatcher(API_URL)

  it('accepts an anonymous public GET through the route matcher', () => {
    const { url, request } = requestFor('/health')
    expect(matcher({ url, request })).toBe(true)
  })

  it('rejects authenticated and personal GETs through the route matcher', () => {
    for (const candidate of [
      requestFor('/health', { token: 'user-a' }),
      requestFor('/api/students/me/profile', { token: 'user-a' }),
      requestFor('/api/students/me/profile'),
    ]) {
      expect(matcher({ url: candidate.url, request: candidate.request })).toBe(
        false,
      )
    }
  })
})

describe('purgeLegacyApiCaches', () => {
  it('deletes the legacy api-cache and leaves other caches alone', async () => {
    const stores = new Map([
      ['api-cache', new Map()],
      ['public-api-cache-v1', new Map()],
      ['workbox-precache-v2', new Map()],
    ])
    const cacheStorage = {
      delete: async (name) => stores.delete(name),
    }

    await expect(purgeLegacyApiCaches(cacheStorage)).resolves.toEqual([
      'api-cache',
    ])
    expect([...stores.keys()]).toEqual([
      'public-api-cache-v1',
      'workbox-precache-v2',
    ])
  })

  it('is a no-op when there is no legacy cache', async () => {
    const cacheStorage = { delete: async () => false }
    await expect(purgeLegacyApiCaches(cacheStorage)).resolves.toEqual([])
  })
})
