// The realistic Sales Mama (3D Insights): a stock AI presenter rendered by Simli as live video, lip-synced and
// with natural facial expression from Sales Mama's own voice. It connects only while a live conversation runs on
// the map (no idle minutes), takes her voice through the audio tap (24 kHz -> 16 kHz PCM16) and plays the
// face's lip-synced copy instead of ours. Without a Simli key, or if the session fails, the stylised avatar
// stands in. The key stays on the server; the browser only ever holds a 5-minute session token.
import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { LogLevel, SimliClient } from 'simli-client';
import { setAudioTap } from '../voice/audio';
import { Down24to16 } from '../../shared/resample';
import type { AvatarFeed } from './Avatar';

const Avatar = lazy(() => import('./Avatar'));
const POSTER = 'mama.face.poster';
type Phase = 'off' | 'connecting' | 'live' | 'failed';

export default function Face({ feed, label, onTalk, reduced, lookLeft, active }: {
  feed: AvatarFeed; label: string; onTalk?: () => void; reduced: boolean; lookLeft: boolean;
  /** A live conversation is running on the map: connect the face. */
  active: boolean;
}) {
  const [available, setAvailable] = useState<boolean | null>(null);
  const [phase, setPhase] = useState<Phase>('off');
  const [why, setWhy] = useState('');
  const [poster, setPoster] = useState<string | null>(() => { try { return localStorage.getItem(POSTER); } catch { return null; } });
  const video = useRef<HTMLVideoElement>(null);
  const audio = useRef<HTMLAudioElement>(null);

  useEffect(() => { fetch('/api/face').then(r => r.json()).then(s => setAvailable(!!s.available)).catch(() => setAvailable(false)); }, []);

  const keepStill = (v: HTMLVideoElement | null) => {
    if (!v || !v.videoWidth) return false;
    const c = document.createElement('canvas'); c.width = 360; c.height = Math.round(360 * v.videoHeight / v.videoWidth);
    c.getContext('2d')?.drawImage(v, 0, 0, c.width, c.height);
    try { const u = c.toDataURL('image/jpeg', 0.85); localStorage.setItem(POSTER, u); setPoster(u); return true; } catch { return false; }
  };

  // First visit: bring the presenter in for a moment, keep a still, and let her go, so the card shows her face
  // from then on (a few seconds of face time, once per browser).
  useEffect(() => {
    if (!available || poster || active || !video.current || !audio.current) return;
    let client: SimliClient | null = null, done = false;
    setPhase('connecting');
    (async () => {
      const res = await fetch('/api/face/token', { method: 'POST' });
      if (!res.ok) throw new Error(await res.text());
      const { session_token } = await res.json() as { session_token: string };
      if (done) return;
      client = new SimliClient(session_token, video.current!, audio.current!, null, LogLevel.ERROR);
      await client.start();
      await new Promise(r => setTimeout(r, 1200));
      keepStill(video.current);
    })().catch(() => { /* the placeholder stays; a tap still works */ }).finally(() => { done = true; if (client) void client.stop(); setPhase(ph => (ph === 'connecting' ? 'off' : ph)); });
    return () => { done = true; if (client) void client.stop(); };
  }, [available, poster, active]);

  useEffect(() => {
    if (!active || !available || !video.current || !audio.current) return;
    let client: SimliClient | null = null, closed = false;
    const down = new Down24to16();
    const end = (p: Phase, w = '') => { setAudioTap(null); if (!closed) { setPhase(p); setWhy(w); } };
    (async () => {
      setPhase('connecting'); setWhy('');
      const res = await fetch('/api/face/token', { method: 'POST' });
      if (!res.ok) throw new Error(await res.text());
      const { session_token } = await res.json() as { session_token: string };
      if (closed) return;
      client = new SimliClient(session_token, video.current!, audio.current!, null, LogLevel.ERROR);
      client.on('error', d => end('failed', d));
      client.on('stop', () => end('off'));
      await client.start();                                  // resolves on the first video frame
      if (closed) { void client.stop(); return; }
      setPhase('live');
      // Sales Mama's voice now drives the face; our speakers go quiet and the face's audio plays instead.
      setAudioTap({
        push: pcm => { try { const out = down.push(pcm); if (out.length) client?.sendAudioData(new Uint8Array(out.buffer, out.byteOffset, out.byteLength)); } catch { /* not open yet */ } },
        interrupt: () => { down.reset(); client?.ClearBuffer(); },
      });
      // Refresh the still of the presenter for when no session is running.
      setTimeout(() => keepStill(video.current), 1500);
    })().catch(e => end('failed', String((e as Error).message ?? e).slice(0, 160)));
    return () => { closed = true; setAudioTap(null); if (client) void client.stop(); setPhase('off'); };
  }, [active, available]);

  // No key, or not available: the stylised Sales Mama.
  if (available === false || (phase === 'failed' && !poster)) {
    return (
      <Suspense fallback={null}>
        <Avatar feed={feed} label={phase === 'failed' ? `Face unavailable. ${label}` : label} onTalk={onTalk} reduced={reduced} lookLeft={lookLeft} />
      </Suspense>
    );
  }
  const status = phase === 'connecting' ? (active ? 'Joining…' : 'Saying hello…') : phase === 'failed' ? `Face unavailable: ${why || 'try again'}` : label;
  return (
    <button type="button" className={`in-face p-${phase}`} onClick={onTalk} aria-label={`Sales Mama, an AI assistant. ${status}. ${onTalk ? 'Tap to talk.' : ''}`}>
      <div className="in-face-frame">
        <video ref={video} autoPlay playsInline muted aria-hidden="true" />
        <audio ref={audio} autoPlay />
        {phase !== 'live' && !(phase === 'connecting' && !active) && (poster ? <img src={poster} alt="" aria-hidden="true" /> : <span className="in-face-ph" aria-hidden="true">Tap to bring Sales Mama in</span>)}
      </div>
      <span className="in-avatar-tag"><b>Sales Mama · AI assistant</b><span>{status}</span></span>
    </button>
  );
}
