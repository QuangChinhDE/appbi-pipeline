import { defineConfig, devices } from '@playwright/test';

/**
 * Suites that run against a live, seeded stack -- real sign-in, API and
 * database -- and so are never part of the golden flows CI runs (`../e2e`).
 * Each spec says in its header how to seed and run it.
 */
export default defineConfig({
  testDir: '.',
  retries: 0,
  // One workspace, several people signing in turn by turn: order matters.
  workers: 1,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  use: {
    baseURL: process.env.E2E_BASE_URL,
    viewport: { width: 1440, height: 1000 },
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'desktop', use: { ...devices['Desktop Chrome'] } }],
});
