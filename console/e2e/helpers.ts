// Shared by the browser tests: open the fixture map with prompts blocked.
import { expect, type Page } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const FILE = 'company-check/reports/map-e2e-clinics.json';
export const FIXTURE = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'fixtures', 'map-e2e-clinics.json'), 'utf8');

const SCENE = `/insights?scene=${encodeURIComponent('company-check/reports/map-e2e-clinics.json')}`;

/** Safety: nothing typed or clicked in a test may reach Claude Code. Prompt frames are dropped and counted. */
export async function guard(page: Page): Promise<string[]> {
  const dropped: string[] = [];
  // Streets (OpenFreeMap tiles) off in tests: no dependency on the internet, and stable snapshots.
  await page.addInitScript(() => { try { localStorage.setItem('mama.streets', 'off'); } catch { /* ignore */ } });
  // The fixture map is served to the browser only: the tests never write into company-check/reports, where
  // Sales Mama's own sync would pick it up. The report list holds just this map.
  await page.route('**/api/reports', route => route.fulfill({ json: [{ path: FILE, kind: 'map', title: 'E2E fixture: clinic companies',
    subtitle: 'fixture', updated: '2026-11-29T00:00:00.000Z', bytes: FIXTURE.length }] }));
  await page.route(`**/api/data?path=${encodeURIComponent(FILE)}`, route => route.fulfill({ contentType: 'application/json', body: FIXTURE }));
  // Never start a paid face session from a test (and keep runs the same with or without a Simli key on the machine).
  await page.route('**/api/face', route => route.fulfill({ json: { available: false, provider: 'simli', face: null } }));
  await page.route('**/api/face/token', route => route.fulfill({ status: 503, body: 'no face in tests' }));
  await page.routeWebSocket(/\/mama$/, ws => {
    const server = ws.connectToServer();
    ws.onMessage(m => { if (String(m).includes('"type":"prompt"')) dropped.push(String(m).slice(0, 160)); else server.send(m); });
    server.onMessage(m => ws.send(m));
  });
  return dropped;
}

export async function open(page: Page, extra = '') {
  await page.goto(SCENE + extra);
  await expect(page.locator('.in-scene')).toBeVisible();
  await expect(page.locator('.in-stack h2')).toHaveText('E2E fixture: clinic companies');
  await expect(page.locator('.in-toplist li, .in-area').first()).toBeVisible();   // outlines loaded: the map can take keys
}

