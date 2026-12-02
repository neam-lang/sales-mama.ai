import { describe, expect, it } from 'vitest';
import { approach, mouthFor, visemeAt, visemesOf } from '../shared/lipsync';

describe('lip-sync', () => {
  it('turns words into rough mouth shapes', () => {
    expect(visemesOf('Tampines')).toEqual(['a', 'm', 'e']);
    expect(visemesOf('Novena')).toEqual(['o', 'f', 'e', 'a']);   // the v puts lip on teeth
    expect(visemesOf('two')).toEqual(['u', 'o']);
    expect(visemesOf('9,618')).toEqual(expect.arrayContaining(['e']));
    expect(visemesOf('hmm')).toEqual(['m']);
    expect(visemesOf('…')).toEqual(['a']);
  });
  it('follows the playback clock through the word timings', () => {
    const words = [{ w: 'Here', start: 0, end: 0.3 }, { w: 'is', start: 0.35, end: 0.5 }, { w: 'Bedok', start: 0.55, end: 1.0 }];
    expect(visemeAt(words, -1)).toBe('rest');
    expect(visemeAt(words, 0.05)).toBe('e');
    expect(visemeAt(words, 0.32)).toBe('rest');      // the gap between words
    expect(visemeAt(words, 0.6)).toBe('m');          // B-
    expect(visemeAt(words, 0.95)).toBe('o');         // -dok
  });
  it('opens with loudness, closes on silence and on m/b/p', () => {
    expect(mouthFor(0, 'a').open).toBe(0);
    expect(mouthFor(0.4, 'a').open).toBeGreaterThan(mouthFor(0.1, 'a').open);
    expect(mouthFor(0.5, 'm').open).toBeLessThan(0.05);
    expect(mouthFor(0.5, 'u').round).toBe(1);
    expect(mouthFor(0.5, null, [0.1, 0.2, 0.6]).wide).toBe(1);     // no timings: bright sound reads as 'ee'
  });
  it('moves smoothly', () => {
    const m = approach({ open: 0, wide: 0.5, round: 0.2 }, { open: 1, wide: 0.5, round: 0.2 }, 1 / 60);
    expect(m.open).toBeGreaterThan(0.1); expect(m.open).toBeLessThan(0.5);
  });
});
