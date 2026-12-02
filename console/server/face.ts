// The realistic Sales Mama face (3D Insights): Simli renders a stock AI presenter, lip-synced to Sales Mama's own
// voice, as live video. Only this server holds the API key; the browser gets a short-lived session token (5 minutes)
// and nothing else. Off unless ~/.config/sales-mama/simli.json {"api_key": "..."} (or SIMLI_API_KEY) exists.
import { existsSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const FILE = join(homedir(), '.config', 'sales-mama', 'simli.json');
const TOKEN_URL = 'https://api.simli.ai/compose/token';
/** Simli's documented default Trinity-2 stock face ("Anna"); a synthetic presenter, not a real person. */
export const DEFAULT_FACE = { id: '14c60d62-6ebf-424d-b626-1f4f91c33b04', name: 'Anna' };

interface FaceConfig { apiKey: string; faceId: string; faceName: string }

export function faceConfig(): FaceConfig | null {
  let d: Record<string, unknown> = {};
  try { if (existsSync(FILE)) d = JSON.parse(readFileSync(FILE, 'utf8')); } catch { return null; }
  const apiKey = String(process.env.SIMLI_API_KEY ?? d.api_key ?? '').trim();
  if (!apiKey) return null;
  const faceId = String(d.face_id ?? DEFAULT_FACE.id).trim();
  return { apiKey, faceId, faceName: String(d.face_name ?? (faceId === DEFAULT_FACE.id ? DEFAULT_FACE.name : 'custom')) };
}

export function faceStatus() {
  const c = faceConfig();
  return { available: !!c, provider: 'simli', face: c?.faceName ?? null, keyFile: FILE };
}

let lastToken = 0;
/** A session token for one face session. Rate-limited (one every 5 s) so a page can't run up the bill. */
export async function faceToken(fetchImpl: typeof fetch = fetch): Promise<{ ok: true; token: string } | { ok: false; status: number; error: string }> {
  const c = faceConfig();
  if (!c) return { ok: false, status: 503, error: `The realistic face is not set up: add {"api_key": "..."} to ${FILE}` };
  if (Date.now() - lastToken < 5000) return { ok: false, status: 429, error: 'Too many face sessions; wait a few seconds.' };
  lastToken = Date.now();
  const res = await fetchImpl(TOKEN_URL, {
    method: 'POST',
    headers: { 'content-type': 'application/json', 'x-simli-api-key': c.apiKey },
    body: JSON.stringify({ faceId: c.faceId, apiVersion: 'v2', handleSilence: true, maxSessionLength: 1800, maxIdleTime: 120,
      audioInputFormat: 'pcm16', streaming_width: 512, streaming_height: 512 }),
  });
  const body = await res.json().catch(() => ({})) as { session_token?: string; detail?: unknown };
  if (!res.ok || !body.session_token || body.session_token === 'FAIL TOKEN') {
    return { ok: false, status: res.status === 403 ? 403 : 502, error: `Simli refused the session (${res.status}): ${JSON.stringify(body.detail ?? body).slice(0, 200)}` };
  }
  return { ok: true, token: body.session_token };
}
