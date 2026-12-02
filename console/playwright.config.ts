// Browser tests for 3D Insights (docs/Sales-Mama-3D-Insights-design-spec.md, Phase 3D-7). Starts its own console on
// port 4199; the fixture map (public aggregates, no account names) is served to the browser, never written into the
// repo. No prompt ever leaves the browser: the tests drop prompt frames on the /mama socket.
import { defineConfig } from '@playwright/test';

const PORT = 4199;
export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  expect: { timeout: 10_000, toHaveScreenshot: { maxDiffPixelRatio: 0.03, animations: 'disabled' } },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  updateSnapshots: 'missing',
  reporter: process.env.CI ? 'line' : 'list',
  use: {
    baseURL: `http://localhost:${PORT}`,
    viewport: { width: 1440, height: 900 },
    launchOptions: { args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] },
    acceptDownloads: true,
  },
  webServer: {
    command: 'npm start',
    env: { MAMA_CONSOLE_PORT: String(PORT) },
    url: `http://localhost:${PORT}/api/geo`,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
