// Sales Mama Console server: localhost only. Serves the React app (Vite middleware),
// a WebSocket bridge to the Claude Code CLI, and read-only repo reads for chips and the rail.
import { createServer, type IncomingMessage } from 'node:http';
import { existsSync, readFileSync, watch } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';
import { WebSocketServer, type WebSocket } from 'ws';
import { createServer as createVite } from 'vite';
import { buildViewer } from './viewer';
import { Run, skipPermissions } from './engine';
import { findRepoRoot, listAccounts, listReports, listSkills, readData, readGeo, readRail, readSource } from './repo';
import type { ClientMsg, ServerMsg } from '../shared/protocol';
import { voiceSession } from './voice/bridge';
import { faceStatus, faceToken } from './face';
import { runMarket, type MarketRequest } from './market';

const HOST = '127.0.0.1';
const PORT = Number(process.env.MAMA_CONSOLE_PORT ?? 4173);
const consoleDir = join(dirname(fileURLToPath(import.meta.url)), '..');
const root = findRepoRoot(consoleDir);
const rail = () => ({ ...readRail(root), ...(skipPermissions() ? { unsafe: true } : {}) });
const allowedHosts = new Set([`localhost:${PORT}`, `127.0.0.1:${PORT}`]);

// Blocks DNS rebinding and other sites' pages from reaching the bridge.
function sameOrigin(req: IncomingMessage): boolean {
  if (!allowedHosts.has(String(req.headers.host))) return false;
  const origin = req.headers.origin;
  return !origin || allowedHosts.has(origin.replace(/^https?:\/\//, ''));
}

const vite = await createVite({
  root: consoleDir,
  configFile: join(consoleDir, 'vite.config.ts'),
  server: { middlewareMode: true, hmr: { port: PORT + 1, host: HOST } },
  appType: 'spa',
  logLevel: 'warn',
});

const http = createServer((req, res) => {
  if (!sameOrigin(req)) { res.writeHead(403).end('Forbidden'); return; }
  const url = new URL(req.url ?? '/', `http://${req.headers.host}`);
  if (url.pathname === '/api/source') {
    const file = readSource(root, url.searchParams.get('path') ?? '');
    if (!file) { res.writeHead(404, { 'content-type': 'text/plain' }).end('Not readable from the console.'); return; }
    res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify(file));
    return;
  }
  if (url.pathname === '/api/data') {
    // A surface's dataRef: a script's JSON output (read-only, allow-listed, ADR-0009).
    const d = readData(root, url.searchParams.get('path') ?? '');
    if (!d.ok) { res.writeHead(d.status, { 'content-type': 'text/plain' }).end(d.error); return; }
    res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify(d.value));
    return;
  }
  if (url.pathname === '/api/market' && req.method === 'POST') {
    // The map's fast lane: a read-only market_map.py question, answered in about a second (no Claude run, no writes).
    let raw = '';
    req.on('data', c => { raw += c; if (raw.length > 4000) req.destroy(); });
    req.on('end', () => {
      let body: MarketRequest;
      try { body = JSON.parse(raw); } catch { res.writeHead(400, { 'content-type': 'text/plain' }).end('bad json'); return; }
      runMarket(root, body).then(r => {
        if (r.ok) res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store', 'x-market-ms': String(r.ms), 'x-market-cached': String(r.cached) }).end(r.body);
        else res.writeHead(r.status, { 'content-type': 'text/plain' }).end(r.error);
      });
    });
    return;
  }
  if (url.pathname === '/api/face' && req.method === 'GET') {
    res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify(faceStatus()));
    return;
  }
  if (url.pathname === '/api/face/token' && req.method === 'POST') {
    // Same-origin only (checked above); the API key never leaves this process.
    faceToken().then(r => {
      if (r.ok) res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify({ session_token: r.token }));
      else res.writeHead(r.status, { 'content-type': 'text/plain' }).end(r.error);
    }, e => res.writeHead(502, { 'content-type': 'text/plain' }).end(`face token failed: ${(e as Error).message}`));
    return;
  }
  if (url.pathname === '/api/geo') {
    // Planning-area outlines for 3D Insights (public open data, read-only).
    const g = readGeo(root);
    if (!g) { res.writeHead(404, { 'content-type': 'text/plain' }).end('knowledge/geo is missing: run python3 scripts/build_geo.py build'); return; }
    res.writeHead(200, { 'content-type': 'application/geo+json', 'cache-control': 'no-cache' }).end(g);
    return;
  }
  if (url.pathname === '/api/viewer') {
    // The bundle a shared page embeds. Built in memory once; nothing is written to disk.
    buildViewer(consoleDir).then(
      b => res.writeHead(200, { 'content-type': 'application/json' }).end(JSON.stringify(b)),
      e => res.writeHead(500, { 'content-type': 'text/plain' }).end(`viewer build failed: ${(e as Error).message}`));
    return;
  }
  if (url.pathname === '/api/skills' || url.pathname === '/api/accounts' || url.pathname === '/api/reports') {
    const body = url.pathname === '/api/skills' ? listSkills(root) : url.pathname === '/api/accounts' ? listAccounts(root) : listReports(root);
    res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify(body));
    return;
  }
  if (url.pathname === '/api/replay') {
    // Recorded streams for design review (?replay=mama-day). Never runs the CLI.
    const name = url.searchParams.get('name') ?? '';
    const file = join(consoleDir, 'test', 'fixtures', `${name}.jsonl`);
    if (!/^[a-z0-9-]+$/.test(name) || !existsSync(file)) { res.writeHead(404).end(); return; }
    res.writeHead(200, { 'content-type': 'text/plain; charset=utf-8' }).end(readFileSync(file, 'utf8'));
    return;
  }
  if (url.pathname === '/api/rail') {
    res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify(rail()));
    return;
  }
  vite.middlewares(req, res);
});

// One run at a time for the whole repo: each run ends with a git sync.
let active: { run: Run; turnId: string } | null = null;
const clients = new Set<WebSocket>();
const broadcast = (msg: ServerMsg) => { const s = JSON.stringify(msg); for (const c of clients) c.send(s); };
const sendRail = () => broadcast({ type: 'rail', rail: rail() });

const wss = new WebSocketServer({ noServer: true, maxPayload: 64 * 1024 });
// Voice (Sales-Mama-Voice-design-spec.md): its own socket, so audio never touches the /mama contract.
const voiceWss = new WebSocketServer({ noServer: true, maxPayload: 256 * 1024 });
voiceWss.on('connection', ws => voiceSession(ws, { accounts: () => listAccounts(root) }));
http.on('upgrade', (req, socket, head) => {
  if (!sameOrigin(req)) { socket.destroy(); return; }
  if (req.url === '/mama/voice') { voiceWss.handleUpgrade(req, socket, head, ws => voiceWss.emit('connection', ws, req)); return; }
  if (req.url !== '/mama') { socket.destroy(); return; }
  wss.handleUpgrade(req, socket, head, ws => wss.emit('connection', ws, req));
});

wss.on('connection', ws => {
  clients.add(ws);
  ws.on('close', () => clients.delete(ws));
  ws.send(JSON.stringify({ type: 'rail', rail: rail() } satisfies ServerMsg));
  if (active) ws.send(JSON.stringify({ type: 'busy' } satisfies ServerMsg));
  ws.on('message', data => {
    let msg: ClientMsg;
    try { msg = JSON.parse(String(data)); } catch { return; }
    if (msg.type === 'stop') { active?.run.stop(); return; }
    if (msg.type !== 'prompt' || typeof msg.text !== 'string' || !msg.text.trim()) return;
    if (active) { ws.send(JSON.stringify({ type: 'busy' } satisfies ServerMsg)); return; }
    const turnId = randomUUID();
    broadcast({ type: 'turn_start', turnId, text: msg.text });
    const run = new Run(root, msg.text.trim(), msg.sessionId, {
      onEvent: event => broadcast({ type: 'event', turnId, event }),
      onEnd: (code, stderr, error) => {
        active = null;
        broadcast({ type: 'turn_end', turnId, code, stderr: stderr.slice(-2000), error });
        sendRail(); // the Stop hook has synced and rebuilt books by now
      },
    }, msg.voice === true, msg.view === 'insights' ? 'insights' : undefined);
    active = { run, turnId };
  });
});

// Refresh the rail when books are rebuilt outside a run (session start, nightly, another terminal).
let railTimer: NodeJS.Timeout | undefined;
try {
  watch(join(root, 'wiki', 'books'), () => { clearTimeout(railTimer); railTimer = setTimeout(sendRail, 400); });
} catch { /* folder missing until the first build */ }

http.listen(PORT, HOST, () => {
  console.log(`\n  Sales Mama Console → http://localhost:${PORT}\n  repo: ${root}\n  Ctrl+C to stop.\n`);
  if (skipPermissions()) console.log('  WARNING: MAMA_SKIP_PERMISSIONS=1, so Claude Code runs with --dangerously-skip-permissions (no approvals).\n');
});

const shutdown = () => { active?.run.stop(); http.close(); void vite.close(); process.exit(0); };
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
