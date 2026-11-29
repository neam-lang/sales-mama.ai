// Without WebGL the Insights route falls back to the flat SVG map with the same numbers.
import { expect, test } from '@playwright/test';
import { guard, open } from './helpers';

let dropped: string[] = [];
test.beforeEach(async ({ page }) => { dropped = await guard(page); });
test.afterEach(() => { expect(dropped, 'a test tried to send a prompt to Claude Code').toEqual([]); });

test.use({ launchOptions: { args: ['--disable-webgl', '--disable-3d-apis'] } });

test('falls back to the flat map', async ({ page }) => {
  await open(page);
  await expect(page.getByRole('button', { name: '3D' })).toBeDisabled();
  await expect(page.locator('.in-top path.in-top-a')).toHaveCount(55);
});
