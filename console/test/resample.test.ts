import { describe, expect, it } from 'vitest';
import { Down24to16 } from '../shared/resample';

describe('24 kHz to 16 kHz', () => {
  it('keeps two samples in three, across chunk joins', () => {
    const r = new Down24to16();
    let n = 0;
    for (let k = 0; k < 10; k++) n += r.push(new Int16Array(2400).fill(1000)).length;
    expect(Math.abs(n - 16000)).toBeLessThanOrEqual(1);
  });
  it('follows a ramp without jumps at the joins', () => {
    const r = new Down24to16();
    const all: number[] = [];
    for (let k = 0; k < 4; k++) all.push(...r.push(Int16Array.from({ length: 300 }, (_, i) => (k * 300 + i) * 10)));
    const steps = all.slice(1).map((v, i) => v - all[i]);
    expect(Math.max(...steps)).toBeLessThanOrEqual(16);
    expect(Math.min(...steps)).toBeGreaterThanOrEqual(14);
  });
});
