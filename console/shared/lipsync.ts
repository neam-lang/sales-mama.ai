// Lip-sync for the Sales Mama avatar (pure, tested). The voice already arrives with word timings (Inworld
// timestamps) and plays through an analyser: the word under the playback clock gives the mouth SHAPE (a rough
// viseme from its letters), the loudness gives how far it OPENS. No phoneme model, no network.
import type { Word } from './voice';

export type Viseme = 'rest' | 'a' | 'e' | 'o' | 'u' | 'm' | 'f';
export interface Mouth { open: number; wide: number; round: number }

const SHAPES: Record<Viseme, Mouth> = {
  rest: { open: 0, wide: 0.5, round: 0.2 },
  a: { open: 1, wide: 0.6, round: 0.25 },      // ah: father, Tampines
  e: { open: 0.55, wide: 1, round: 0 },        // ee/eh: Singapore, see
  o: { open: 0.75, wide: 0.25, round: 0.85 },  // oh: Novena, go
  u: { open: 0.35, wide: 0.1, round: 1 },      // oo: you, two
  m: { open: 0, wide: 0.55, round: 0.15 },     // m b p: lips closed
  f: { open: 0.2, wide: 0.7, round: 0 },       // f v: lip on teeth
};

/** The visemes of a written word, in order (letters to rough mouth shapes; digits read as their words). */
export function visemesOf(word: string): Viseme[] {
  const DIGITS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine'];
  const w = word.toLowerCase().replace(/\d/g, d => DIGITS[Number(d)]).replace(/[^a-z]/g, '');
  const out: Viseme[] = [];
  for (let i = 0; i < w.length; i++) {
    const c = w[i], n = w[i + 1] ?? '';
    let v: Viseme | null = null;
    if ('mbp'.includes(c)) v = 'm';
    else if ('fv'.includes(c)) v = 'f';
    else if (c === 'o' && n === 'o') { v = 'u'; i++; }
    else if (c === 'e' && n === 'e') { v = 'e'; i++; }
    else if (c === 'a') v = 'a';
    else if (c === 'e' || c === 'i' || c === 'y') v = 'e';
    else if (c === 'o') v = 'o';
    else if (c === 'u' || c === 'w') v = 'u';
    if (v && out[out.length - 1] !== v) out.push(v);
  }
  return out.length ? out : ['a'];
}

/** The viseme under the playback clock `t` (seconds since the speech started), or 'rest' between words. */
export function visemeAt(words: Word[], t: number): Viseme {
  if (t < 0) return 'rest';
  const w = words.find(x => t >= x.start && t < x.end);
  if (!w) return 'rest';
  const vs = visemesOf(w.w);
  const k = Math.min(vs.length - 1, Math.floor(((t - w.start) / Math.max(0.05, w.end - w.start)) * vs.length));
  return vs[k];
}

/** Mouth targets: shape from the viseme (or, without word timings, from the voice's bands), opening scaled by loudness. */
export function mouthFor(level: number, viseme: Viseme | null, bands: [number, number, number] = [0, 0, 0]): Mouth {
  const loud = Math.max(0, Math.min(1, level * 2.2));
  if (loud < 0.04) return SHAPES.rest;
  let shape = viseme && viseme !== 'rest' ? SHAPES[viseme] : null;
  if (!shape) {
    const [lo, mid, hi] = bands;
    shape = hi > mid && hi > lo * 0.8 ? SHAPES.e : lo > mid * 1.3 ? SHAPES.o : SHAPES.a;
  }
  const open = shape === SHAPES.m ? 0.02 : Math.min(1, shape.open * (0.35 + 0.75 * loud));
  return { open, wide: shape.wide, round: shape.round };
}

/** Smooth toward a target (per-frame), so the mouth never snaps. */
export function approach(cur: Mouth, target: Mouth, dt: number, speed = 18): Mouth {
  const k = 1 - Math.exp(-speed * dt);
  return { open: cur.open + (target.open - cur.open) * k, wide: cur.wide + (target.wide - cur.wide) * k, round: cur.round + (target.round - cur.round) * k };
}
