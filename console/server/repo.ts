// Read-only access to the repo: who the user is, the bento rail, and source chips.
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { join, normalize, resolve, sep } from 'node:path';
import { parse as parseYaml } from 'yaml';
import { bookFromJson, teamFromJson } from '../shared/book';
import { dataRefAllowed } from '../shared/a2ui';
import { sendWindow, type MarketWindow } from '../shared/window';
import type { Me, Rail } from '../shared/protocol';

/** Folders a source chip may open. Everything else (e.g. .env, .git) is refused. */
const READABLE = ['wiki/', 'raw/', 'knowledge/', 'log/', 'reps/', 'templates/', 'docs/',
  'company-check/reports/', 'company-check/evidence/', 'company-check/leads/', 'company-check/README.md']; // never company-check/data/
const MAX_BYTES = 256 * 1024;

export function findRepoRoot(start: string): string {
  let dir = resolve(start);
  for (;;) {
    if (existsSync(join(dir, 'AGENTS.md')) && existsSync(join(dir, 'knowledge'))) return dir;
    const up = resolve(dir, '..');
    if (up === dir) throw new Error(`Not inside the Sales Mama repo: ${start}`);
    dir = up;
  }
}

function frontmatter(text: string): Record<string, any> {
  const m = /^---\r?\n([\s\S]*?)\r?\n---/.exec(text);
  if (!m) return {};
  try { return parseYaml(m[1]) ?? {}; } catch { return {}; }
}

export function currentUser(root: string): { email: string; me: Me | null } {
  let email = process.env.MAMA_USER_EMAIL ?? '';
  if (!email) {
    try { email = execFileSync('git', ['config', 'user.email'], { cwd: root, encoding: 'utf8' }).trim(); } catch { /* unset */ }
  }
  const dir = join(root, 'reps');
  if (!email || !existsSync(dir)) return { email, me: null };
  for (const f of readdirSync(dir).filter(f => f.endsWith('.md'))) {
    const meta = frontmatter(readFileSync(join(dir, f), 'utf8'));
    if (String(meta.email ?? '').toLowerCase() === email.toLowerCase()) {
      return {
        email,
        me: {
          id: String(meta.id ?? f.replace(/\.md$/, '')), name: String(meta.name ?? ''), email,
          role: String(meta.role ?? 'rep'), markets: (meta.markets ?? []).map(String),
        },
      };
    }
  }
  return { email, me: null };
}

export function readRail(root: string, now = new Date()): Rail {
  const { email, me } = currentUser(root);
  if (!me) {
    return {
      me: null, book: null, team: null, windows: [], bookPath: null,
      problem: email ? `No rep profile for ${email}. Run /mama-setup.` : 'git user.email is not set. Run /mama-setup.',
    };
  }
  const bookPath = `wiki/books/${me.id}.md`;
  const read = (p: string) => (existsSync(join(root, p)) ? readFileSync(join(root, p), 'utf8') : null);
  const json = (p: string) => { try { const t = read(p); return t ? JSON.parse(t) : null; } catch { return null; } };
  const bookJson = json(`wiki/books/${me.id}.json`);
  const teamJson = me.role === 'manager' ? json('wiki/books/team.json') : null;
  let windows: Rail['windows'] = [];
  let marketCfg: Record<string, MarketWindow> = {};
  try {
    const markets = parseYaml(read('knowledge/markets.yaml') ?? '')?.markets ?? {};
    windows = me.markets.filter(m => markets[m]).map(m => sendWindow(m, markets[m] as MarketWindow, now));
    // Only what the header clocks need; holidays as YYYY-MM-DD strings.
    marketCfg = Object.fromEntries(me.markets.filter(m => markets[m]).map(m => {
      const c = markets[m];
      const holidays = (c.holidays ?? []).map((h: unknown) => (h instanceof Date ? h.toISOString() : String(h)).slice(0, 10));
      return [m, { tz: String(c.tz), send_windows: c.send_windows, holidays }];
    }));
  } catch { /* leave the clocks out */ }
  return {
    me, bookPath, windows, markets: marketCfg,
    allocation: me.role === 'manager' ? pendingAllocation(root) : null,
    book: bookJson ? bookFromJson(bookJson) : null,
    team: teamJson ? teamFromJson(teamJson) : null,
    problem: bookJson ? undefined : `wiki/books/${me.id}.json isn't built yet. It appears after the next session start or sync.`,
  };
}

/** The newest allocation proposal still waiting for the manager (status empty or `proposed`). */
function pendingAllocation(root: string): Rail['allocation'] {
  const dir = join(root, 'log', 'allocation');
  if (!existsSync(dir)) return null;
  const latest = readdirSync(dir).filter(f => /^\d{4}-\d{2}-\d{2}(-\d+)?\.md$/.test(f)).sort().pop();
  if (!latest) return null;
  const meta = frontmatter(readFileSync(join(dir, latest), 'utf8'));
  const status = String(meta.status ?? '').trim();
  if (status && status !== 'proposed') return null;
  return { path: `log/allocation/${latest}`, date: String(meta.date ?? latest.slice(0, 10)).slice(0, 10), leads: Number(meta.leads ?? 0) };
}

/** Resolve a repo-relative path inside `allowed` folders, symlinks included. null when not allowed. */
function safeFile(root: string, rel: string, allowed: string[]): { clean: string; real: string } | null {
  const clean = normalize(rel.replace(/\\/g, '/').replace(/^\/+/, '').replace(/#.*$/, '')).split(sep).join('/');
  if (clean.split('/').includes('..') || !allowed.some(p => clean.startsWith(p))) return null;
  const full = resolve(root, clean);
  if (!existsSync(full)) return null;
  const real = realpathSync(full);
  const realRoot = realpathSync(root) + sep;
  // A symlink must land inside an allowed folder too (e.g. not wiki/x.md → .env).
  if (!real.startsWith(realRoot) || !allowed.some(p => real.slice(realRoot.length).split(sep).join('/').startsWith(p))) return null;
  return statSync(real).isFile() ? { clean, real } : null;
}

/** Read one repo file for a source chip. Returns null when the path is not allowed. */
export function readSource(root: string, rel: string): { path: string; text: string; truncated: boolean } | null {
  const f = safeFile(root, rel, READABLE);
  if (!f) return null;
  const buf = readFileSync(f.real);
  return { path: f.clean, text: buf.subarray(0, MAX_BYTES).toString('utf8'), truncated: buf.length > MAX_BYTES };
}

const MAX_DATA_BYTES = 4 * 1024 * 1024;

/** A surface's dataRef: a script's JSON output, read-only, inside the data folders (ADR-0009). */
export function readData(root: string, rel: string): { ok: true; value: unknown } | { ok: false; status: number; error: string } {
  if (!dataRefAllowed(rel)) return { ok: false, status: 404, error: 'Not a data file the console may read.' };
  const f = safeFile(root, rel, READABLE);
  if (!f) return { ok: false, status: 404, error: `${rel} not found. Run the script that writes it first.` };
  if (statSync(f.real).size > MAX_DATA_BYTES) return { ok: false, status: 413, error: `${rel} is over 4 MB.` };
  try { return { ok: true, value: JSON.parse(readFileSync(f.real, 'utf8')) }; }
  catch (e) { return { ok: false, status: 422, error: `${rel} is not valid JSON: ${(e as Error).message}` }; }
}

// ---------------------------------------------------------------------------------------------
// Composer and palette data (read-only, spec §5.2–5.3)
// ---------------------------------------------------------------------------------------------
const MANAGER_SKILLS = new Set(['mama-manager', 'mama-allocate', 'mama-scan', 'mama-vam', 'mama-nightly', 'mama-weekly', 'mama-ingest']);
export interface SkillInfo { name: string; description: string; role: 'rep' | 'manager' | 'anyone' }

/** Skills from .agents/skills/<name>/SKILL.md frontmatter, first sentence of the description. */
export function listSkills(root: string): SkillInfo[] {
  const dir = join(root, '.agents', 'skills');
  if (!existsSync(dir)) return [];
  return readdirSync(dir).filter(d => existsSync(join(dir, d, 'SKILL.md'))).sort().map(name => {
    const meta = frontmatter(readFileSync(join(dir, name, 'SKILL.md'), 'utf8'));
    const desc = String(meta.description ?? '').replace(/\s+/g, ' ').trim();
    const first = (/^(.+?[.!?])(\s|$)/.exec(desc)?.[1] ?? desc).slice(0, 160);
    const role: SkillInfo['role'] = MANAGER_SKILLS.has(name) ? 'manager' : name.startsWith('company-') ? 'anyone' : 'rep';
    return { name, description: first, role };
  });
}

export interface AccountInfo { id: string; name: string; market: string; tier: string; stage: string; owner: string; score: number | null }

/** Accounts for @-mentions. A rep sees only their own (rule 16); the manager sees all. */
export function listAccounts(root: string): AccountInfo[] {
  const { me } = currentUser(root);
  const dir = join(root, 'wiki', 'accounts');
  if (!me || !existsSync(dir)) return [];
  const out: AccountInfo[] = [];
  for (const f of readdirSync(dir).filter(f => f.endsWith('.md'))) {
    const m = frontmatter(readFileSync(join(dir, f), 'utf8'));
    const owner = String(m.owner ?? '').trim();
    if (me.role !== 'manager' && owner !== me.id) continue;
    const score = Number(m.score);
    out.push({ id: String(m.id ?? f.replace(/\.md$/, '')), name: String(m.name ?? ''), market: String(m.market ?? ''),
      tier: String(m.tier ?? ''), stage: String(m.stage ?? ''), owner, score: Number.isFinite(score) ? score : null });
  }
  return out.sort((a, b) => (b.score ?? -1) - (a.score ?? -1) || a.name.localeCompare(b.name));
}

// ---------------------------------------------------------------------------------------------
// Reports (spec §3, Phase 5): saved views and report data files, newest first. Read-only listing.
// ---------------------------------------------------------------------------------------------
export interface ReportInfo { path: string; kind: 'weekly' | 'allocation' | 'insights' | 'map' | 'company' | 'view'; title: string; subtitle: string; updated: string; bytes: number }

function jsonHead(file: string): Record<string, any> {
  try { return JSON.parse(readFileSync(file, 'utf8')); } catch { return {}; }
}

export function listReports(root: string): ReportInfo[] {
  const out: ReportInfo[] = [];
  const add = (dir: string, test: RegExp, make: (name: string, full: string) => Omit<ReportInfo, 'path' | 'updated' | 'bytes'> | null) => {
    const abs = join(root, dir);
    if (!existsSync(abs)) return;
    for (const name of readdirSync(abs)) {
      if (!test.test(name)) continue;
      const full = join(abs, name);
      const st = statSync(full);
      if (!st.isFile() || st.size > 4 * 1024 * 1024) continue;
      const info = make(name, full);
      if (info) out.push({ ...info, path: `${dir}/${name}`, updated: st.mtime.toISOString(), bytes: st.size });
    }
  };
  add('log/weekly', /^\d{4}-W\d{2}\.json$/, name => ({ kind: 'weekly', title: `Weekly review · ${name.replace('.json', '')}`, subtitle: 'Funnel, calibration, conversion' }));
  add('log/allocation', /^\d{4}-\d{2}-\d{2}(-\d+)?\.json$/, (name, full) => {
    const d = jsonHead(full);
    return { kind: 'allocation', title: `Allocation · ${name.replace('.json', '')}`, subtitle: `${(d.rows ?? []).length} leads · ${d.status ?? 'proposed'}` };
  });
  add('company-check/reports', /^insights-.+\.json$/, (_, full) => {
    const d = jsonHead(full);
    return { kind: 'insights', title: String(d.title ?? 'Company insights'), subtitle: (d.summary ?? [])[0] ? String(d.summary[0]).slice(0, 120) : 'Registry insights' };
  });
  add('company-check/reports', /^map-.+\.json$/, (_, full) => {
    const d = jsonHead(full);
    return { kind: 'map', title: String(d.title ?? 'Market map'), subtitle: (d.summary ?? [])[0] ? String(d.summary[0]).slice(0, 120) : '3D market map' };
  });
  add('company-check/reports', /^\d{4}-\d{2}-\d{2}-[0-9A-Z]+\.json$/, (_, full) => {
    const d = jsonHead(full);
    return d.verdict ? { kind: 'company', title: String(d.name ?? d.query ?? 'Company check'), subtitle: `${d.verdict} · ${d.score ?? '?'}/100 · UEN ${d.uen ?? '?'}` } : null;
  });
  add('company-check/reports', /\.(view|cards)\.md$/, name => ({ kind: 'view', title: name.replace(/\.(view|cards)\.md$/, ''), subtitle: 'Saved view' }));
  return out.sort((a, b) => b.updated.localeCompare(a.updated));
}

// ---------------------------------------------------------------------------------------------
// 3D Insights (Sales-Mama-3D-Insights-design-spec.md §9): the planning-area outlines, read-only.
// ---------------------------------------------------------------------------------------------
const GEO_FILE = 'knowledge/geo/sg_planning_areas.geojson';
let geoCache: { mtime: number; body: string } | null = null;

/** The 55 URA planning areas as GeoJSON text (public open data, bundled in knowledge/geo/). */
export function readGeo(root: string): string | null {
  const f = join(root, GEO_FILE);
  if (!existsSync(f)) return null;
  const mtime = statSync(f).mtimeMs;
  if (!geoCache || geoCache.mtime !== mtime) geoCache = { mtime, body: readFileSync(f, 'utf8') };
  return geoCache.body;
}
