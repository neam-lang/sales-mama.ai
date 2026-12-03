// Bundle budget (Frontend spec §9 Phase 7; 3D Insights spec §6.1): build into a temp folder and fail when the main
// bundle or the lazily loaded 3D stage grows past its gzip budget. Run: npm run budget
import { build } from 'vite';
import { mkdtempSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { gzipSync } from 'node:zlib';

const BUDGET_KB = { main: 480, stage: 450, share: 60, avatar: 220, face: 220, basemap: 340 };   // gzip; main was 448 KB, the stage 256 KB (2026-11-29)

const out = mkdtempSync(join(tmpdir(), 'mama-budget-'));
try {
  await build({ logLevel: 'error', build: { outDir: out, emptyOutDir: true } });
  const assets = join(out, 'assets');
  const sizes = readdirSync(assets).filter(f => f.endsWith('.js')).map(f => ({ f, kb: gzipSync(readFileSync(join(assets, f))).length / 1024 }));
  const pick = (rx: RegExp) => sizes.filter(s => rx.test(s.f)).sort((a, b) => b.kb - a.kb)[0];
  const rows: [string, { f: string; kb: number } | undefined, number][] = [
    ['main', pick(/^index-/), BUDGET_KB.main], ['3D stage (lazy)', pick(/^Stage-/), BUDGET_KB.stage], ['share (lazy)', pick(/^share-/), BUDGET_KB.share], ['avatar (lazy)', pick(/^Avatar-/), BUDGET_KB.avatar], ['face (lazy)', pick(/^Face-/), BUDGET_KB.face], ['streets map (lazy)', pick(/^BaseMap-/), BUDGET_KB.basemap],
  ];
  let bad = 0;
  for (const [name, s, max] of rows) {
    if (!s) { console.log(`MISSING  ${name}: no chunk found`); bad++; continue; }
    const ok = s.kb <= max;
    if (!ok) bad++;
    console.log(`${ok ? 'ok      ' : 'OVER    '} ${name.padEnd(16)} ${s.kb.toFixed(1).padStart(7)} KB gz / ${max} KB  (${s.f})`);
  }
  process.exitCode = bad ? 1 : 0;
} finally {
  rmSync(out, { recursive: true, force: true });
}
