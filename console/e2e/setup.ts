// Put the fixture map where the console lists maps, and take it away again after the run.
import { copyFileSync, mkdirSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));

export const FIXTURE = 'company-check/reports/map-e2e-clinics.json';

export default function setup() {
  const repo = join(here, '..', '..');
  mkdirSync(join(repo, 'company-check', 'reports'), { recursive: true });
  copyFileSync(join(here, 'fixtures', 'map-e2e-clinics.json'), join(repo, FIXTURE));
  return () => rmSync(join(repo, FIXTURE), { force: true });
}
