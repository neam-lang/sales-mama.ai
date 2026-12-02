// The live greeting waits for the realistic face (src/insights/voiceLink.ts).
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dropGreeting, faceWillGreet, greetNow, GREET_WAIT_MS, holdGreeting, setFaceGreets } from '../src/insights/voiceLink';

afterEach(() => { vi.useRealTimers(); dropGreeting(); setFaceGreets(false); });

describe('greeting with the face', () => {
  it('is said when the face is on screen, once', () => {
    const say = vi.fn();
    setFaceGreets(true);
    expect(faceWillGreet()).toBe(true);
    holdGreeting(say);
    expect(say).not.toHaveBeenCalled();
    greetNow(); greetNow();
    expect(say).toHaveBeenCalledTimes(1);
  });
  it('is said anyway after the wait, so nobody sits in silence', () => {
    vi.useFakeTimers();
    const say = vi.fn();
    holdGreeting(say);
    vi.advanceTimersByTime(GREET_WAIT_MS - 1); expect(say).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1); expect(say).toHaveBeenCalledTimes(1);
  });
  it('is said at once when the face fails or leaves', () => {
    const say = vi.fn();
    setFaceGreets(true); holdGreeting(say);
    setFaceGreets(false);
    expect(say).toHaveBeenCalledTimes(1);
  });
  it('is dropped when the conversation ends first', () => {
    vi.useFakeTimers();
    const say = vi.fn();
    holdGreeting(say); dropGreeting();
    vi.advanceTimersByTime(GREET_WAIT_MS * 2);
    expect(say).not.toHaveBeenCalled();
  });
});
