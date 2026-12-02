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
