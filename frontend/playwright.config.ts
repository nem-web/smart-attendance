import { defineConfig, devices } from '@playwright/test';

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
    baseURL: process.env.PLAYWRIGHT_TEST_BASE_URL || 'http://127.0.0.1:5173',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  webServer: process.env.PLAYWRIGHT_SKIP_WEBSERVER === 'true'
    ? undefined
    : {
        command: 'npm run dev -- --host 127.0.0.1 --port 5173 --strictPort',
        url: 'http://127.0.0.1:5173/login',
        reuseExistingServer: !process.env.CI,
        timeout: 60 * 1000,
        env: {
          VITE_API_URL: 'http://127.0.0.1:8000',
          VITE_ML_SERVICE_URL: 'http://127.0.0.1:8001',
          VITE_TELEMETRY_ENABLED: 'true',
          VITE_TELEMETRY_ENDPOINT: 'http://127.0.0.1:5173/__telemetry',
        },
      },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
});
