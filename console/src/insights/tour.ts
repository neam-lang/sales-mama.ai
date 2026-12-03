// The Market Tour (3D Insights spec §2, §6.4): five stops from market_map.py `tour`, each one sentence and
// one camera move. The script wrote every word and number; this only steps through them on a clock.
import { useCallback, useEffect, useRef, useState } from 'react';
import type { StoryStop } from '../../shared/geo';

/** A story chapter (market_map.py tour): sentence, figure, lens and camera all come from the script. */
export type TourStop = StoryStop;

/** Seconds a stop stays on screen: the flight, then time to read the sentence (about 2.6 words a second). */
export function dwellFor(stop: TourStop, reduced: boolean): number {
  const words = stop.text.split(/\s+/).length;
  return Math.min(12, Math.max(7, 2.4 + words / 2.6)) + (reduced ? -1 : 0);
}

export interface Tour { stops: TourStop[]; index: number; playing: boolean }

export function useTour(stops: TourStop[] | undefined, reduced: boolean, onStop: (s: TourStop, i: number) => void,
  /** finished: the story ran to its last chapter (not ended early). */
  onEnd: (finished: boolean) => void,
  busy: () => boolean = () => false) {
  const [tour, setTour] = useState<Tour | null>(null);
  const cb = useRef({ onStop, onEnd });
  cb.current = { onStop, onEnd };

  const start = useCallback(() => { if (stops?.length) setTour({ stops, index: 0, playing: true }); }, [stops]);
  const end = useCallback(() => { setTour(null); cb.current.onEnd(false); }, []);
  const go = useCallback((d: number) => setTour(t => {
    if (!t) return t;
    const index = t.index + d;
    if (index < 0) return t;
    if (index >= t.stops.length) { queueMicrotask(() => cb.current.onEnd(true)); return null; }
    return { ...t, index };
  }), []);
  const toggle = useCallback(() => setTour(t => (t ? { ...t, playing: !t.playing } : t)), []);

  // Each stop: move the camera and the measures, then wait and step on.
  useEffect(() => {
    if (!tour) return;
    cb.current.onStop(tour.stops[tour.index], tour.index);
  }, [tour?.index, tour?.stops]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!tour?.playing) return;
    // Step on after the dwell, but never in the middle of Sales Mama's sentence.
    let id = setTimeout(function step() { if (busy()) id = setTimeout(step, 300); else go(1); }, dwellFor(tour.stops[tour.index], reduced) * 1000);
    return () => clearTimeout(id);
  }, [tour?.playing, tour?.index, tour?.stops, reduced, go]);   // eslint-disable-line react-hooks/exhaustive-deps

  return { tour, start, end, next: () => go(1), prev: () => go(-1), toggle };
}
