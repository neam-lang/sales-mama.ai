// 3D Insights in a real browser: route, views with identical numbers, keyboard, tour, fallbacks, share, snapshots.
import { expect, test } from '@playwright/test';
import { FIXTURE, guard, open } from './helpers';

let dropped: string[] = [];
test.beforeEach(async ({ page }) => { dropped = await guard(page); });
test.afterEach(() => { expect(dropped, 'a test tried to send a prompt to Claude Code').toEqual([]); });

test('the route opens from the nav and by g i', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Insights' }).first().click();
  await expect(page).toHaveURL(/\/insights/);
  await page.goto('/');
  await page.keyboard.press('g'); await page.keyboard.press('i');
  await expect(page).toHaveURL(/\/insights/);
});

test('3D, Top and Table show the same numbers', async ({ page }) => {
  await open(page);
  await expect(page.locator('.in-deck canvas')).toBeVisible();
  const first = page.locator('.in-toplist li').first();
  const [name, value] = [await first.locator('span').textContent(), await first.locator('b').textContent()];
  await page.keyboard.press('t');
  await expect(page.locator('.in-top path.in-top-a')).toHaveCount(55);
  await page.getByRole('button', { name: 'Table' }).click();
  await expect(page.locator('.in-table tbody tr')).toHaveCount(55);
  const row = page.locator('.in-table tbody tr').first();
  await expect(row.locator('th button')).toHaveText(name!);
  await expect(row.locator('td').first()).toHaveText(value!);
});

test('keyboard: step through areas, clear, tour, end', async ({ page }) => {
  await open(page);
  await page.keyboard.press(']');
  await expect(page.locator('.in-area h3')).toContainText(/\w/);
  await expect(page).toHaveURL(/area=/);
  await page.keyboard.press('Escape');
  await expect(page.locator('.in-area')).toHaveCount(0);
  await page.keyboard.press('g');
  await expect(page.locator('.in-tour')).toContainText('1 of 5');
  await page.keyboard.press('.');
  await expect(page.locator('.in-tour')).toContainText('2 of 5');
  await page.keyboard.press('Escape');
  await expect(page.locator('.in-tour')).toHaveCount(0);
  await page.keyboard.press('h');
  await expect(page.getByRole('button', { name: 'Buildings' })).toHaveAttribute('aria-pressed', 'true');
});

test('G on a map without a tour never asks Sales Mama', async ({ page }) => {
  const noTour = JSON.parse(FIXTURE);
  delete noTour.sections.map.story;
  await page.route('**/api/data?**', route => route.fulfill({ json: noTour }));
  await open(page);
  await page.keyboard.press('g');
  await expect(page.locator('.in-notice')).toContainText('no tour yet');
  await expect(page.locator('.in-tour')).toHaveCount(0);
});

test('share downloads a self-contained page', async ({ page }) => {
  await open(page);
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: 'Share' }).click()]);
  expect(dl.suggestedFilename()).toBe('map-e2e-clinics.html');
  const html = await (await import('node:fs')).promises.readFile((await dl.path())!, 'utf8');
  expect(html).not.toMatch(/<script|<link|src="http/i);
  expect((html.match(/<tr><th scope="row">/g) ?? []).length).toBe(55);
});

test('Sales Mama fronts the map: visible, tap to talk, M hides her', async ({ page }) => {
  await open(page);
  const av = page.locator('.in-avatar');
  await expect(av).toBeVisible();
  await expect(av.locator('canvas')).toBeVisible();
  await expect(av).toHaveAttribute('aria-label', /Sales Mama/);
  await page.keyboard.press('m');
  await expect(av).toHaveCount(0);
  await page.keyboard.press('m');
  await expect(av).toBeVisible();
  await page.getByRole('button', { name: 'Table' }).click();
  await expect(av).toHaveCount(0);
});

test('phone width: no sideways scroll', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test.describe('reduced motion', () => {
  test.use({ contextOptions: { reducedMotion: 'reduce' } });
  test('no panorama', async ({ page }) => {
    await open(page);
    await expect(page.getByRole('button', { name: 'Panorama' })).toBeDisabled();
  });
});

test.describe('snapshots', () => {
  test('top, light', async ({ page }) => { await page.emulateMedia({ reducedMotion: 'reduce' }); await open(page, '&view=top'); await expect(page.locator('.in-stage')).toHaveScreenshot('top-light.png'); });
  test('table', async ({ page }) => { await open(page, '&view=table'); await expect(page.locator('.in-stage')).toHaveScreenshot('table.png'); });
  test('top, dark', async ({ page }) => {
    await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
    await open(page, '&view=top');
    await expect(page.locator('.in-stage')).toHaveScreenshot('top-dark.png');
  });
  test('3d', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });   // no halo pulse, cuts instead of flights: a still frame
    await open(page);
    await page.waitForTimeout(2500);
    await expect(page.locator('.in-stage')).toHaveScreenshot('3d.png', { maxDiffPixelRatio: 0.08 });
  });
});

test('from an area to leads: funnel, shortlist, and saving goes through Sales Mama', async ({ page }) => {
  const dropped = await guard(page);
  const fx = JSON.parse(FIXTURE);
  const map = Object.values(fx.sections).find((s: any) => s?.kind === 'map3d') as any;
  const area = map.areas[0];
  const leads = {
    title: `Leads in ${area.name}: clinic companies`, summary: [`${area.name}: 2 best-fit leads from 40 clinic companies.`], order: ['map'],
    sections: { map: { ...map, focus: [area.id], camera: 'frame-focus' } },
    leads: { area: area.name, area_ids: [area.id], segment: 'clinics', noun: 'clinic companies', score_rule: 'fit 0-100 from the registry',
      funnel: [{ key: 'area', label: 'Clinic companies', n: 40, note: '' }, { key: 'addressable', label: 'Addressable', n: 30, note: '' },
        { key: 'premises', label: 'Own premises', n: 12, note: '' }, { key: 'new', label: 'Not yet ours', n: 10, note: '' }, { key: 'shortlist', label: 'Shortlist', n: 2, note: '' }],
      rows: [1, 2].map(i => ({ rank: i, uen: `20200000${i}K`, name: `CLINIC ${i} PTE. LTD.`, ssic: '86201', ssic_desc: 'Clinics', registered: '2015-01-01',
        annual_return: '2026-05-01', officers: 3, postal: '', area: area.id, area_name: area.name, score: 80 - i, signals: ['11 yrs', 'own unit'], approx: true })) },
  };
  const asked: any[] = [];
  await page.route('**/api/market', route => { asked.push(route.request().postDataJSON()); return route.fulfill({ json: leads }); });
  await open(page, '&view=table');
  await page.locator('.in-table tbody tr').first().click();
  await page.getByRole('button', { name: /^Find leads in / }).click();
  await expect(page.locator('.in-leads')).toBeVisible();
  expect(asked[0]).toMatchObject({ cmd: 'leads', segment: expect.any(String) });
  expect(asked[0].area).toBeTruthy();
  await expect(page.locator('.in-funnel li')).toHaveCount(5);
  await expect(page.locator('.in-leadlist li')).toHaveCount(2);
  await expect(page.locator('.in-leadlist li').first()).toContainText('Clinic 1 Pte');
  await expect(page.getByRole('button', { name: 'Download CSV' })).toBeEnabled();
  const before = dropped.length;
  await page.getByRole('button', { name: /^Save 2 to my leads/ }).click();
  await expect.poll(() => dropped.length).toBe(before + 1);                 // a prompt, caught by the guard
  expect(dropped.at(-1)).toContain('scripts/market_map.py leads');
});
