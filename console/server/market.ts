// The map's fast lane (3D Insights): a market question the map understands runs the read-only scripts/market_map.py
// directly, without a Claude Code run, so the scene arrives in about a second instead of 20-60 s. Read-only and
// deterministic: no --out (nothing is written to the repo), a fixed command and argument allow-list, no shell.
// Anything the map doesn't understand still goes to Sales Mama as a question (ADR-0006 keeps every write a prompt).
import { spawn } from 'node:child_process';
import { join } from 'node:path';

export interface MarketRequest {
  cmd: 'overview' | 'area' | 'rank' | 'compare' | 'size' | 'stats' | 'tour' | 'leads';
  segment?: string; area?: string; areas?: string; by?: string; top?: number; product?: string; test?: string; x?: string; y?: string;
}

const SEGMENTS = new Set(['clinics', 'fnb', 'retail', 'logistics', 'professional_services', 'education', 'all']);
const BY = new Set(['base', 'addressable', 'density', 'growth', 'age', 'ontime', 'accounts', 'penetration', 'coverage', 'whitespace', 'hubs']);
const PRODUCTS = new Set(['it-care', 'cloud-phone', 'managed-wifi', 'bundle']);
const TESTS = new Set(['outliers', 'concentration', 'hotspots', 'trend', 'correlate']);
const XY = new Set(['base', 'addressable', 'density', 'growth', 'age', 'ontime', 'hubs', 'whitespace']);
const PLACE = /^[a-z][a-z -]{1,39}$/i;

/** The argument vector for a request, or an error. Every value is checked against an allow-list. */
export function marketArgs(r: MarketRequest): string[] | { error: string } {
  const args: string[] = [r.cmd];
  const bad = (m: string) => ({ error: m });
  if (!['overview', 'area', 'rank', 'compare', 'size', 'stats', 'tour', 'leads'].includes(r.cmd)) return bad('unknown command');
  if (r.segment && r.segment !== 'all') { if (!SEGMENTS.has(r.segment)) return bad('unknown segment'); args.push('--segment', r.segment); }
  if (r.cmd === 'area') { if (!r.area || !PLACE.test(r.area)) return bad('area?'); args.push('--area', r.area); }
  // Leads: read-only here (never --save; saving a lead list is a prompt to Sales Mama, ADR-0006).
  if (r.cmd === 'leads') {
    if (!r.area || !PLACE.test(r.area)) return bad('area?');
    args.push('--area', r.area, '--top', String(Math.min(50, Math.max(1, Math.round(r.top ?? 25)))));
  }
  if (r.cmd === 'rank') {
    if (r.by && !BY.has(r.by)) return bad('unknown measure');
    args.push('--by', r.by ?? 'base', '--top', String(Math.min(20, Math.max(1, Math.round(r.top ?? 10)))));
  }
  if (r.cmd === 'compare') {
    const parts = (r.areas ?? '').split(',').map(s => s.trim());
    if (parts.length !== 2 || !parts.every(p => PLACE.test(p))) return bad('two places?');
    args.push('--areas', parts.join(','));
  }
  if (r.cmd === 'size') {
    if (!r.product || !PRODUCTS.has(r.product)) return bad('product?');
    args.push('--product', r.product);
    if (r.area) { if (!PLACE.test(r.area)) return bad('area?'); args.push('--area', r.area); }
  }
  if (r.cmd === 'stats') {
    if (!r.test || !TESTS.has(r.test)) return bad('test?');
    args.push('--test', r.test);
    if (r.area) { if (!PLACE.test(r.area)) return bad('area?'); args.push('--area', r.area); }
    if (r.x) { if (!XY.has(r.x)) return bad('x?'); args.push('--x', r.x); }
    if (r.y) { if (!XY.has(r.y)) return bad('y?'); args.push('--y', r.y); }
  }
  return args;
}

const cache = new Map<string, { at: number; body: string }>();
const TTL = 10 * 60_000;                                  // the registry index changes monthly; ten minutes is plenty

/** Run one read-only market question. Cached per argument vector; at most 30 s. */
export function runMarket(root: string, r: MarketRequest): Promise<{ ok: true; body: string; cached: boolean; ms: number } | { ok: false; status: number; error: string }> {
  const args = marketArgs(r);
  if (!Array.isArray(args)) return Promise.resolve({ ok: false, status: 400, error: args.error });
  const key = args.join('\u0000');
  const hit = cache.get(key);
  if (hit && Date.now() - hit.at < TTL) return Promise.resolve({ ok: true, body: hit.body, cached: true, ms: 0 });
  const t0 = Date.now();
  return new Promise(resolve => {
    const child = spawn(process.env.MAMA_PYTHON || 'python3', [join(root, 'scripts', 'market_map.py'), ...args], { cwd: root, timeout: 30_000 });
    let out = '', err = '';
    child.stdout.on('data', d => { out += d; });
    child.stderr.on('data', d => { err += d; });
    child.on('error', e => resolve({ ok: false, status: 500, error: e.message }));
    child.on('close', code => {
      if (code !== 0) { resolve({ ok: false, status: 422, error: (err || out).trim().split('\n').pop()?.slice(0, 300) || `exit ${code}` }); return; }
      try { JSON.parse(out); } catch { resolve({ ok: false, status: 500, error: 'market_map.py did not return JSON' }); return; }
      cache.set(key, { at: Date.now(), body: out });
      resolve({ ok: true, body: out, cached: false, ms: Date.now() - t0 });
    });
  });
}
