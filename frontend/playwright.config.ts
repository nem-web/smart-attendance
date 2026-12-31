import { defineConfig, devices } from '@playwright/test';

const SMOKE_PORT = 5174;
const DEFAULT_BASE_URL = `http://127.0.0.1:${SMOKE_PORT}`;

export default defineConfig({
  testDir: './e2e',
  timeout: 30 * 1000,
  globalTimeout: 5 * 60 * 1000,
  expect: {
    timeout: 5000
  },
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    actionTimeout: 10 * 1000,
    navigationTimeout: 15 * 1000,
    baseURL: process.env.PLAYWRIGHT_TEST_BASE_URL || DEFAULT_BASE_URL,
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  webServer: process.env.PLAYWRIGHT_SKIP_WEBSERVER === 'true'
    ? undefined
    : {
        command: `npm run dev -- --host 127.0.0.1 --port ${SMOKE_PORT} --strictPort`,
        url: `${DEFAULT_BASE_URL}/login`,
        // Dedicated port avoids silently reusing an ordinary dev server on 5173
        // that lacks the pinned smoke telemetry configuration.
        reuseExistingServer: false,
        timeout: 60 * 1000,
        env: {
          VITE_API_URL: 'http://127.0.0.1:8000',
          VITE_ML_SERVICE_URL: 'http://127.0.0.1:8001',
          VITE_TELEMETRY_ENABLED: 'true',
          VITE_TELEMETRY_ENDPOINT: `${DEFAULT_BASE_URL}/__telemetry`,
          VITE_TELEMETRY_SAMPLE_RATE: '1',
        },
      },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
});
