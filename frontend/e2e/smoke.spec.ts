import { test, expect, type Page, type Request } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const perfBaseline = JSON.parse(
  fs.readFileSync(path.join(__dirname, 'perf-baseline.json'), 'utf-8'),
);

const API_ORIGIN = 'http://127.0.0.1:8000';
const ML_ORIGIN = 'http://127.0.0.1:8001';
const TELEMETRY_PATH = '/__telemetry';

const SYNTHETIC_TOKEN = 'mock-session-marker';
const SYNTHETIC_EMAIL = 'smoke-user@example.test';
const SYNTHETIC_PASSWORD = 'SmokePassword123!';
const SYNTHETIC_NAME = 'Smoke Teacher';

const SENSITIVE_PATTERNS = [
  /mock-session-marker/i,
  /smoke-user@example\.test/i,
  /SmokePassword123!/i,
  /data:image\//i,
  /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/,
];

type TelemetryEvent = Record<string, unknown>;

async function installDeterministicMocks(page: Page) {
  const telemetryEvents: TelemetryEvent[] = [];
  const unexpectedApiRequests: string[] = [];

  await page.route(`**${TELEMETRY_PATH}`, async (route) => {
    const request: Request = route.request();
    const rawBody = request.postData();
    if (rawBody) {
      try {
        telemetryEvents.push(JSON.parse(rawBody));
      } catch {
        telemetryEvents.push({ raw: rawBody });
      }
    }
    await route.fulfill({ status: 204, body: '' });
  });

  await page.route(`${API_ORIGIN}/**`, async (route) => {
    const url = new URL(route.request().url());
    const pathname = url.pathname;
    const method = route.request().method();

    if (method === 'GET' && pathname === '/api/health') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'ok' }),
      });
    }

    if (method === 'POST' && pathname === '/api/auth/register') {
      return route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'Registered (mock)' }),
      });
    }

    if (method === 'POST' && pathname === '/api/auth/login') {
      return route.fulfill({
        status: 403,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Please verify your email before logging in.' }),
      });
    }

    if (method === 'GET' && pathname === '/api/analytics/dashboard-stats') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          attendance_rate: 88,
          attendance_trend: 2,
          absent_count: 3,
          late_count: 1,
          total_students: 24,
        }),
      });
    }

    if (method === 'GET' && pathname === '/api/analytics/attendance-trend') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([]),
      });
    }

    if (method === 'GET' && pathname === '/api/schedule/today') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ classes: [] }),
      });
    }

    if (method === 'GET' && pathname.startsWith('/api/notifications')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ notifications: [], unread_count: 0 }),
      });
    }

    if (method === 'GET' && pathname.includes('/subjects')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([]),
      });
    }

    if (method === 'GET' && pathname.startsWith('/api/teacher/')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([]),
      });
    }

    if (method === 'GET' && pathname.startsWith('/api/reports')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([]),
      });
    }

    unexpectedApiRequests.push(`${method} ${pathname}`);
    return route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ detail: `Unmocked API request: ${method} ${pathname}` }),
    });
  });

  await page.route(`${ML_ORIGIN}/**`, async (route) => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname === '/health/ready') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'ready', ready: true, phase: 'ready' }),
      });
    }
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ status: 'ok' }),
    });
  });

  // Avoid external network flakiness in CI.
  await page.route('https://**/*', async (route) => {
    await route.fulfill({ status: 204, body: '' });
  });

  return { telemetryEvents, unexpectedApiRequests };
}

async function assertCapturedTelemetryIsSafe(events: TelemetryEvent[]) {
  await expect
    .poll(() => events.some((e) => e.type === 'web_vital'), {
      timeout: 5000,
      message: 'Expected at least one web_vital telemetry event to be captured',
    })
    .toBe(true);

  for (const event of events) {
    const serialized = JSON.stringify(event);
    for (const pattern of SENSITIVE_PATTERNS) {
      expect(serialized, `Sensitive pattern ${pattern} leaked into telemetry`).not.toMatch(pattern);
    }
    expect(event).not.toHaveProperty('email');
    expect(event).not.toHaveProperty('token');
    expect(event).not.toHaveProperty('password');
    expect(event).not.toHaveProperty('stack');
    expect(event).not.toHaveProperty('image');
  }
}

async function seedTeacherSession(page: Page) {
  await page.addInitScript(
    ({ token, name, email }) => {
      localStorage.setItem('token', token);
      localStorage.setItem(
        'user',
        JSON.stringify({ name, email, role: 'teacher' }),
      );
    },
    { token: SYNTHETIC_TOKEN, name: SYNTHETIC_NAME, email: SYNTHETIC_EMAIL },
  );
}

test.describe('Frontend Smoke & Privacy-Safe Telemetry', () => {
  test('redirects unauthenticated root and protected routes to login', async ({ page }) => {
    const pageErrors: string[] = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));
    const { telemetryEvents, unexpectedApiRequests } = await installDeterministicMocks(page);

    await page.goto('/');
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole('heading', { name: /sign in to your account/i })).toBeVisible();
    await expect(page.getByRole('button', { name: /submit login form/i })).toBeVisible();

    await page.goto('/manage-schedule');
    await expect(page).toHaveURL(/\/login$/);

    await page.goto('/messaging');
    await expect(page).toHaveURL(/\/login$/);

    expect(pageErrors).toEqual([]);
    expect(unexpectedApiRequests).toEqual([]);
    await assertCapturedTelemetryIsSafe(telemetryEvents);
  });

  test('completes teacher registration and unverified login flow with mocked API', async ({ page }) => {
    const pageErrors: string[] = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));
    const { telemetryEvents, unexpectedApiRequests } = await installDeterministicMocks(page);

    await page.goto('/register');
    await page.getByRole('button', { name: /i am a teacher/i }).click();

    await page.locator('input[name="name"]').fill(SYNTHETIC_NAME);
    await page.locator('input[name="email"]').fill(SYNTHETIC_EMAIL);
    await page.locator('input[name="collegeName"]').fill('Smoke University');
    await page.locator('select[name="branch"]').selectOption('cse');
    await page.locator('input[name="employee_id"]').fill('EMP-SMOKE-01');
    await page.locator('input[name="phone"]').fill('0000000000');
    await page.locator('input[name="password"]').fill(SYNTHETIC_PASSWORD);

    page.once('dialog', (dialog) => dialog.accept());
    await page.getByRole('button', { name: /create account/i }).click();

    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole('heading', { name: /sign in to your account/i })).toBeVisible();

    await page.getByLabel(/email address/i).fill(SYNTHETIC_EMAIL);
    await page.locator('#password-input').fill(SYNTHETIC_PASSWORD);
    await page.getByRole('button', { name: /submit login form/i }).click();

    await expect(page.getByText(/verify your email/i)).toBeVisible();
    expect(pageErrors).toEqual([]);
    expect(unexpectedApiRequests).toEqual([]);
    await assertCapturedTelemetryIsSafe(telemetryEvents);
  });

  test('navigates teacher dashboard and strips OAuth hash tokens without telemetry leakage', async ({ page }) => {
    const pageErrors: string[] = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));
    const { telemetryEvents, unexpectedApiRequests } = await installDeterministicMocks(page);

    await page.goto(
      `/oauth-callback#token=${SYNTHETIC_TOKEN}&role=teacher&email=${encodeURIComponent(SYNTHETIC_EMAIL)}&name=${encodeURIComponent(SYNTHETIC_NAME)}`,
    );
    await expect(page).toHaveURL(/\/dashboard$/);
    expect(page.url()).not.toContain('#');
    expect(page.url()).not.toContain(SYNTHETIC_TOKEN);

    await expect(page.getByRole('link', { name: /smart attendance/i })).toBeVisible();
    await page.getByRole('link', { name: /^reports$/i }).click();
    await expect(page).toHaveURL(/\/reports$/);

    expect(pageErrors).toEqual([]);
    expect(unexpectedApiRequests).toEqual([]);
    await assertCapturedTelemetryIsSafe(telemetryEvents);
  });

  test('keeps login and dashboard mobile layouts free of horizontal overflow', async ({ page }) => {
    const pageErrors: string[] = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));
    const { unexpectedApiRequests } = await installDeterministicMocks(page);

    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/login');
    await expect(page.getByRole('heading', { name: /sign in to your account/i })).toBeVisible();

    const loginOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(loginOverflow).toBeLessThanOrEqual(1);

    await seedTeacherSession(page);
    await page.goto('/dashboard');
    await page.getByRole('button', { name: /open menu/i }).click();
    await expect(page.locator('#mobile-menu')).toBeVisible();

    const dashboardOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(dashboardOverflow).toBeLessThanOrEqual(1);
    expect(pageErrors).toEqual([]);
    expect(unexpectedApiRequests).toEqual([]);
  });

  test('captures privacy-safe telemetry and meets /login performance baseline', async ({ page }) => {
    const { telemetryEvents, unexpectedApiRequests } = await installDeterministicMocks(page);

    await page.goto('/login', { waitUntil: 'load' });
    await expect(page.getByRole('heading', { name: /sign in to your account/i })).toBeVisible();

    // Wait for a real FCP paint entry instead of defaulting a missing entry to 0.
    await page.waitForFunction(
      () => performance.getEntriesByName('first-contentful-paint').length > 0,
      { timeout: 5000 },
    );

    const navMetrics = await page.evaluate(() => {
      const nav = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined;
      const fcp = performance.getEntriesByName('first-contentful-paint')[0];
      return {
        ttfbMs: nav ? Math.round(Math.max(0, nav.responseStart)) : -1,
        fcpMs: fcp ? Math.round(fcp.startTime) : -1,
        domContentLoadedMs: nav ? Math.round(nav.domContentLoadedEventEnd) : -1,
        loadMs: nav ? Math.round(nav.loadEventEnd) : -1,
      };
    });

    // Trigger pagehide flush so CLS / LCP / INP telemetry events are emitted.
    await page.evaluate(() => {
      window.dispatchEvent(new Event('pagehide'));
    });

    await assertCapturedTelemetryIsSafe(telemetryEvents);
    await expect
      .poll(
        () => telemetryEvents.some((e) => e.type === 'web_vital' && e.name === 'CLS'),
        { timeout: 5000, message: 'Expected a CLS web_vital telemetry event after flush' },
      )
      .toBe(true);

    const clsEvents = telemetryEvents.filter(
      (e) => e.type === 'web_vital' && e.name === 'CLS' && typeof e.value === 'number',
    );
    const cls = clsEvents.length > 0 ? Number(clsEvents[clsEvents.length - 1].value) : -1;

    const metrics = {
      ...navMetrics,
      cls,
    };

    const budget = perfBaseline.routes['/login'];
    const withinBudget =
      metrics.ttfbMs >= 0 &&
      metrics.fcpMs >= 0 &&
      metrics.domContentLoadedMs >= 0 &&
      metrics.loadMs >= 0 &&
      metrics.cls >= 0 &&
      metrics.ttfbMs <= budget.ttfbMs &&
      metrics.fcpMs <= budget.fcpMs &&
      metrics.domContentLoadedMs <= budget.domContentLoadedMs &&
      metrics.loadMs <= budget.loadMs &&
      metrics.cls <= budget.cls;

    const summary = {
      route: '/login',
      metrics,
      thresholds: budget,
      telemetryEventCount: telemetryEvents.length,
      telemetryVitalNames: telemetryEvents
        .filter((e) => e.type === 'web_vital')
        .map((e) => e.name),
      status: withinBudget ? 'pass' : 'fail',
    };

    const outputDir = path.join(__dirname, '..', 'test-results');
    fs.mkdirSync(outputDir, { recursive: true });
    fs.writeFileSync(
      path.join(outputDir, 'perf-summary.json'),
      JSON.stringify(summary, null, 2),
    );

    expect(unexpectedApiRequests).toEqual([]);
    expect(metrics.ttfbMs).toBeGreaterThanOrEqual(0);
    expect(metrics.fcpMs).toBeGreaterThanOrEqual(0);
    expect(metrics.ttfbMs).toBeLessThanOrEqual(budget.ttfbMs);
    expect(metrics.fcpMs).toBeLessThanOrEqual(budget.fcpMs);
    expect(metrics.domContentLoadedMs).toBeLessThanOrEqual(budget.domContentLoadedMs);
    expect(metrics.loadMs).toBeLessThanOrEqual(budget.loadMs);
    expect(metrics.cls).toBeGreaterThanOrEqual(0);
    expect(metrics.cls).toBeLessThanOrEqual(budget.cls);
  });
});
