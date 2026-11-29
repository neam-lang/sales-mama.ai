// Shared by the browser tests: open the fixture map with prompts blocked.
import { expect, type Page } from '@playwright/test';

const SCENE = `/insights?scene=${encodeURIComponent('company-check/reports/map-e2e-clinics.json')}`;

/** Safety: nothing typed or clicked in a test may reach Claude Code. Prompt frames are dropped and counted. */
export async function guard(page: Page): Promise<string[]> {
  const dropped: string[] = [];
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

