// The 3D stage (3D Insights spec §6): the Island, Insight Towers, labels, halos and account pins, drawn
// with deck.gl and no basemap. Loaded lazily, so the main bundle stays as it was. Everything it draws
// comes from the bound map3d data; camera framing is computed here from the polygons.
import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import DeckGL from '@deck.gl/react';
import { AmbientLight, DirectionalLight, FlyToInterpolator, LightingEffect, MapView, WebMercatorViewport, type PickingInfo } from '@deck.gl/core';
import { ArcLayer, ColumnLayer, LineLayer, PathLayer, PolygonLayer, ScatterplotLayer, TextLayer } from '@deck.gl/layers';
import { CollisionFilterExtension } from '@deck.gl/extensions';

const collision = new CollisionFilterExtension();
import { breaksOf, colourOf, fmt, heightOf, MEASURES, rankBy, unionBox, type BBox, type Measure, type Poly, type RGB } from '../../shared/geo';
import type { StageArea, StageProps, StageHandle } from './types';
import type { LeadRow } from '../../shared/geo';

/** Camera easing: slow out, slow in, like a real camera move rather than a jump. */
const easeInOut = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2);
const easeOut = (t: number) => 1 - (1 - t) ** 3;
/** Heat ramp, cool to hot: pale violet, violet, deep violet, lime. k is 0..1 (square-root of the share of the hottest cell). */
const HEAT: RGB[] = [[196, 181, 253], [139, 92, 246], [109, 40, 217], [155, 194, 26], [200, 240, 49]];
function heatRGB(k: number): RGB {
  const x = Math.max(0, Math.min(1, k)) * (HEAT.length - 1), i = Math.min(HEAT.length - 2, Math.floor(x)), f = x - i;
  return HEAT[i].map((c, j) => Math.round(c + (HEAT[i + 1][j] - c) * f)) as RGB;
}

const hex = (h: string): RGB => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
const THEME = {
  light: { land: hex('#FFFFFF'), edge: hex('#D9D3EA'), ink: hex('#16131F'), card: hex('#FFFFFF'), lime: hex('#9BC21A'), pin: hex('#6D28D9'), dim: 0.35 },
  dark: { land: hex('#1A1724'), edge: hex('#3A3449'), ink: hex('#F4F2FA'), card: hex('#1A1724'), lime: hex('#C8F031'), pin: hex('#A78BFA'), dim: 0.35 },
};
const PITCH = 52, BEARING = -14;
const lighting = new LightingEffect({
  ambient: new AmbientLight({ color: [255, 255, 255], intensity: 1.15 }),
  sun: new DirectionalLight({ color: [255, 255, 255], intensity: 1.6, direction: [-2, -4, -3] }),   // from the north-west
});

interface PolyRow { area: StageArea; poly: Poly }
interface LabelRow { area: StageArea; text: string; pos: [number, number, number] }

type VS = { longitude: number; latitude: number; zoom: number; pitch: number; bearing: number; transitionDuration?: number | 'auto'; transitionInterpolator?: any;
  transitionEasing?: (t: number) => number; maxPitch?: number; minZoom?: number; maxZoom?: number };
const LIMITS = { maxPitch: 75, minZoom: 8.5, maxZoom: 17.5 };

/** Fit a box from straight above, then lean in: a pitched camera shows the far side smaller, so zoom in a
 *  little and keep the bottom clear for the legend. */
function fit(box: BBox, w: number, h: number, pad: number, lean = 0.45): Pick<VS, 'longitude' | 'latitude' | 'zoom'> {
  const W = Math.max(300, w), H = Math.max(300, h);
  const p = Math.min(pad, Math.min(W, H) / 5);
  const vp = new WebMercatorViewport({ width: W, height: H });
  const { longitude, latitude, zoom } = vp.fitBounds([[box[0], box[1]], [box[2], box[3]]],
    { padding: { top: p * 0.6, bottom: Math.min(H / 4, p + 110), left: p, right: p + 50 } });
  return { longitude, latitude, zoom: Math.min(zoom + lean, 13.5) };
}
/** Towers keep their proportion to the view: shorter as you zoom in (a 4 km tower over one town is a wall). */
const towerScale = (zoom: number) => Math.round(Math.min(1, Math.max(0.22, 2 ** ((10.7 - zoom) * 0.9))) * 20) / 20;

export const Stage = forwardRef<StageHandle, StageProps>(function Stage(p, ref) {
  const { areas, height, colour, breaks, scheme, theme, selected, onSelect, focus, halos, pins, showPins, reduced, arcs, beam, hexes, showHexes, streets } = p;
  const lens = p.lens ?? 'size';
  const leads = p.leads ?? null;
  const hexOn = !!(showHexes && hexes?.cells.length);
  const box = useRef<HTMLDivElement>(null);
  const deckRef = useRef<any>(null);
  // The real map underneath (streets, water, parks, 3D buildings), following the camera. Lazy; optional.
  const mapBox = useRef<HTMLDivElement>(null);
  const base = useRef<import('./BaseMap').BaseMap | null>(null);
  const [baseReady, setBaseReady] = useState(false);
  const streetsRef = useRef(false);
  streetsRef.current = !!streets && baseReady;
  const [size, setSize] = useState({ w: 900, h: 600 });
  const [vs, setVs] = useState<VS | null>(null);
  const [pulse, setPulse] = useState(0);
  const [orbiting, setOrbiting] = useState(false);
  const [drifting, setDrifting] = useState(false);
  const t = THEME[theme];

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setSize({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, []);

  const islandBox = useMemo(() => unionBox(areas.filter(a => a.mainland).map(a => a.bbox)), [areas]);
  // A flight: the duration follows the distance (a hop is quick, across the island takes longer), with a gentle
  // zoom-out arc in between (FlyTo) and an ease at both ends. Capped so a story chapter never waits on the camera.
  // Camera moves run on our own clock (requestAnimationFrame), not deck.gl's transitions: a re-render mid-flight
  // can't cancel them, the street map follows every frame, and any drag, wheel or key hands control straight back.
  const vsRef = useRef<VS | null>(null);
  const sizeRef = useRef(size);
  sizeRef.current = size;
  const anim = useRef(0);
  const animate = useCallback((target: Partial<VS>, ms: number | 'auto', kind: 'fly' | 'linear', easing: (t: number) => number = easeInOut) => {
    cancelAnimationFrame(anim.current);
    const start: VS = vsRef.current ?? { ...LIMITS, longitude: 103.82, latitude: 1.35, zoom: 10, pitch: PITCH, bearing: BEARING };
    const end: VS = { ...start, ...target };
    end.zoom = Math.max(LIMITS.minZoom, Math.min(LIMITS.maxZoom, end.zoom));
    end.pitch = Math.max(0, Math.min(LIMITS.maxPitch, end.pitch));
    const clean = (v: VS): VS => ({ ...LIMITS, longitude: v.longitude, latitude: v.latitude, zoom: v.zoom, pitch: v.pitch, bearing: v.bearing });
    if (reduced || ms === 0) { setVs(clean(end)); return; }
    const dims = { width: sizeRef.current.w, height: sizeRef.current.h };
    const fi = new FlyToInterpolator({ speed: 1.15, curve: 1.3 });
    const dur = ms === 'auto' ? Math.max(900, Math.min(2600, fi.getDuration({ ...start, ...dims }, { ...end, ...dims }) || 1400)) : ms;
    const t0 = performance.now();
    const step = (now: number) => {
      const k = Math.min(1, (now - t0) / dur), e = easing(k);
      let cur: VS;
      if (kind === 'fly') {
        const f = fi.interpolateProps({ ...start, ...dims }, { ...end, ...dims }, e) as any;
        cur = { ...end, longitude: f.longitude, latitude: f.latitude, zoom: f.zoom, pitch: f.pitch, bearing: f.bearing };
      } else {
        const l = (a: number, b: number) => a + (b - a) * e;
        cur = { ...end, longitude: l(start.longitude, end.longitude), latitude: l(start.latitude, end.latitude), zoom: l(start.zoom, end.zoom),
          pitch: l(start.pitch, end.pitch), bearing: l(start.bearing, end.bearing) };
      }
      setVs(clean(cur));
      if (k < 1) anim.current = requestAnimationFrame(step);
    };
    anim.current = requestAnimationFrame(step);
  }, [reduced]);
  useEffect(() => () => cancelAnimationFrame(anim.current), []);
  /** A flight: duration from the distance, a gentle zoom-out arc in between, eased at both ends. */
  const fly = useCallback((target: Partial<VS>, ms?: number) => animate(target, ms ?? 'auto', 'fly'), [animate]);
  const frame = useCallback((ids: string[], ms?: number) => {
    const boxes = areas.filter(a => ids.includes(a.id)).map(a => a.bbox);
    if (!boxes.length) return;
    const one = boxes.length === 1;
    const f = fit(unionBox(boxes), size.w, size.h, one ? 170 : 110, one ? 0.1 : boxes.length > 4 ? 0.35 : -0.2);
    // keep the neighbours in view; with streets on, a single town flies in close enough to see its 3D buildings
    fly({ ...f, zoom: Math.min(f.zoom + (one && streetsRef.current ? 2 : 0), one ? (streetsRef.current ? 14.6 : 11.9) : 12), pitch: one && streetsRef.current ? 60 : 50, bearing: BEARING }, ms);
  }, [areas, fly, size]);
  const home = useCallback((ms?: number) => fly({ ...fit(islandBox, size.w, size.h, 30, 0.7), pitch: PITCH, bearing: BEARING }, ms), [fly, islandBox, size]);

  // First frame: the island (or the scene's focus) once the stage has a size.
  const framed = useRef('');
  const intro = useRef<null | (() => void)>(null);
  useEffect(() => {
    const key = `${p.sceneKey}|${size.w > 0}`;
    if (framed.current === key || !areas.length) return;
    framed.current = key;
    if (!vs && !reduced) {
      // Opening shot: straight down from high over the strait, then a slow swoop to the scene, columns rising.
      const f = fit(islandBox, size.w, size.h, 30, 0.7);
      setVs({ ...LIMITS, ...f, zoom: f.zoom - 1.7, pitch: 0, bearing: BEARING + 35, latitude: f.latitude - 0.04 });
      // The swoop starts once deck.gl has drawn its first frame (onLoad), not on a timer that can beat it.
      intro.current = () => {
        if (focus.length && p.camera === 'frame-focus') frame(focus, 2800);
        else animate({ ...fit(islandBox, sizeRef.current.w, sizeRef.current.h, 30, 0.7), pitch: PITCH, bearing: BEARING }, 2800, 'linear');
      };
      return;
    }
    if (focus.length && p.camera === 'frame-focus') frame(focus, vs ? undefined : 0); else home(vs ? undefined : 0);
  }, [p.sceneKey, p.camera, focus, areas.length, size.w, frame, home, vs]);

  useImperativeHandle(ref, () => ({
    home: () => home(),
    frame: (ids: string[]) => frame(ids),
    rotate: (deg: number) => { const v = vsRef.current; if (v) animate({ bearing: v.bearing + deg }, 700, 'linear'); },
    tilt: (deg: number) => { const v = vsRef.current; if (v) animate({ pitch: v.pitch + deg }, 600, 'linear'); },
    zoom: (d: number) => { const v = vsRef.current; if (v) animate({ zoom: v.zoom + d }, 650, 'linear', easeOut); },
    flyTo: (lon: number, lat: number, zoom = 15.7) => fly({ longitude: lon, latitude: lat, zoom, pitch: 60 }),
    orbit: (on: boolean) => setOrbiting(on && !reduced),
    drift: (on: boolean) => setDrifting(on && !reduced),
    snapshot: () => {
      const d0 = deckRef.current?.deck;
      const under = base.current?.canvas();
      if (d0 && under) {                                    // Share: the real map and the data in one picture
        try {
          d0.redraw('share');
          const top: HTMLCanvasElement = d0.getCanvas?.() ?? d0.canvas;
          const c = document.createElement('canvas'); c.width = top.width; c.height = top.height;
          const g = c.getContext('2d')!; g.drawImage(under, 0, 0, c.width, c.height); g.drawImage(top, 0, 0);
          return c.toDataURL('image/png');
        } catch { /* fall back to the data alone */ }
      }
      const d = deckRef.current?.deck;
      if (!d) return null;
      try { d.redraw('share'); const c: HTMLCanvasElement | null = d.getCanvas?.() ?? d.canvas; return c ? c.toDataURL('image/png') : null; } catch { return null; }
    },
  }), [home, frame, fly, animate, reduced]);

  // Panorama: +6 degrees a second, tilted to 60, until any input (spec §6.4). Off with reduced motion.
  useEffect(() => {
    p.onOrbit?.(orbiting);
    if (!orbiting) return;
    cancelAnimationFrame(anim.current);
    setVs(v => v && { ...v, pitch: Math.max(v.pitch, 58), transitionDuration: 0, transitionInterpolator: undefined });
    let raf = 0, last = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000); last = now;
      setVs(v => v && { ...v, bearing: v.bearing + 6 * dt, transitionDuration: 0, transitionInterpolator: undefined });
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    const stop = () => setOrbiting(false);
    const el = box.current;
    el?.addEventListener('pointerdown', stop); el?.addEventListener('wheel', stop, { passive: true });
    window.addEventListener('keydown', stop);
    return () => { cancelAnimationFrame(raf); el?.removeEventListener('pointerdown', stop); el?.removeEventListener('wheel', stop); window.removeEventListener('keydown', stop); };
  }, [orbiting]);   // eslint-disable-line react-hooks/exhaustive-deps

  // Story drift: while a chapter is read, the camera keeps turning slowly (2° a second), so the scene stays alive.
  useEffect(() => {
    if (!drifting || orbiting) return;
    cancelAnimationFrame(anim.current);
    let raf = 0, last = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000); last = now;
      setVs(v => v && { ...v, bearing: v.bearing + 2 * dt, transitionDuration: 0, transitionInterpolator: undefined });
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    const stop = () => setDrifting(false);
    const el = box.current;
    el?.addEventListener('pointerdown', stop); el?.addEventListener('wheel', stop, { passive: true });
    return () => { cancelAnimationFrame(raf); el?.removeEventListener('pointerdown', stop); el?.removeEventListener('wheel', stop); };
  }, [drifting, orbiting]);

  useEffect(() => {
    if (!streets || !mapBox.current) return;
    let gone = false;
    import('./BaseMap').then(m => {
      if (gone || !mapBox.current) return;
      base.current = m.createBaseMap(mapBox.current, theme, e => p.onStreets?.(`offline: ${e}`));
      setBaseReady(true); p.onStreets?.('on');
    }).catch(e => p.onStreets?.(`offline: ${String(e)}`));
    return () => { gone = true; base.current?.destroy(); base.current = null; setBaseReady(false); };
  }, [streets]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { base.current?.setTheme(theme); }, [theme, baseReady]);
  useEffect(() => { if (vs && base.current) base.current.sync(vs); }, [vs, baseReady]);

  // Whitespace halos breathe slowly (off with reduced motion).
  useEffect(() => {
    if ((!halos.length && !beam && lens !== 'opportunity' && !leads?.length) || reduced) return;
    let raf = 0, last = 0;
    const tick = (now: number) => { if (now - last > 50) { last = now; setPulse((now / 2400) % 1); } raf = requestAnimationFrame(tick); };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [halos.length, beam, reduced, lens, leads?.length]);

  const max = useMemo(() => Math.max(1, ...areas.map(a => Number(a.values[height] ?? 0))), [areas, height]);
  const rows = useMemo<PolyRow[]>(() => areas.flatMap(a => a.polys.map(poly => ({ area: a, poly }))), [areas]);
  const scale = towerScale(vs?.zoom ?? 10.5);
  // With streets on, the towers turn translucent, and more so as you fly in, so the city shows through.
  const onStreets = streets && baseReady;
  // With streets on, the data steps aside as you fly in: towers over the island, then low tinted footprints over a
  // town (zoom 11.5 → 13), so the real streets and 3D buildings carry the scene. Labels and outlines stay.
  const z = vs?.zoom ?? 10;
  const sink = onStreets ? Math.max(0, Math.min(1, (z - 11.5) / 1.5)) : 0;      // 0 = full towers, 1 = footprints
  const towerAlpha = onStreets ? Math.round(255 * (0.82 - 0.6 * sink)) : 255;
  const heatOn = lens === 'heat' && !hexOn;
  // Heat lays the areas flat and faint (outlines stay), so the glows read as the street-level picture.
  const elevFactor = (1 - 0.97 * sink) * (heatOn ? 0 : 1);
  const lensAlpha = heatOn ? 0.2 : 1;
  const elev = useCallback((a: StageArea) => heightOf(a.values[height] as number | null, max) * (a.id === selected ? 1.08 : 1), [height, max, selected]);
  const top = useCallback((a: StageArea) => (hexOn ? 0 : elev(a) * scale * elevFactor), [elev, scale, hexOn, elevFactor]);
  const dimmed = focus.length > 1 ? new Set(focus) : null;

  const labels = useMemo<LabelRow[]>(() => {
    const best = rankBy(areas, height).slice(0, 10).map(a => a.id);
    const ids = new Set([...best, ...(selected ? [selected] : []), ...focus.slice(0, 6)]);
    return areas.filter(a => ids.has(a.id)).map(a => ({
      area: a, pos: [a.label[0], a.label[1], top(a) + 60],
      text: `${a.name}\n${fmt(height, a.values[height] as number | null, { approx: a.approx })}`,
    }));
  }, [areas, height, selected, focus, top]);

  const pinRows = useMemo(() => {
    if (!showPins) return [];
    const by = new Map<string, number>();
    return pins.map(pin => {
      const a = areas.find(x => x.id === pin.area);
      if (!a) return null;
      if (pin.lon != null && pin.lat != null) return { pin, pos: [pin.lon, pin.lat, hexOn ? 40 : top(a) + 30] as [number, number, number] };   // building position
      const k = by.get(a.id) ?? 0; by.set(a.id, k + 1);
      const ang = k * 2.39996, r = 0.0016 * Math.sqrt(k + 1);          // a small sunflower around the label point
      return { pin, pos: [a.label[0] + Math.cos(ang) * r, a.label[1] + Math.sin(ang) * r, hexOn ? 40 : top(a) + 30] as [number, number, number] };
    }).filter(Boolean) as { pin: typeof pins[number]; pos: [number, number, number] }[];
  }, [pins, showPins, areas, top, hexOn]);

  const haloRows = useMemo(() => areas.filter(a => halos.includes(a.id)), [areas, halos]);
  const hexMax = useMemo(() => Math.max(1, ...(hexes?.cells ?? []).map(c => c[2])), [hexes]);
  const hexBreaks = useMemo(() => breaksOf((hexes?.cells ?? []).map(c => c[2])), [hexes]);
  const beamArea = beam ? areas.find(a => a.id === beam) ?? null : null;
  // Heat: building-level hexagons when the scene has them, otherwise each area's count at its centre.
  const heatPoints = useMemo<[number, number, number][]>(() => (hexes?.cells.length ? hexes.cells
    : areas.map(a => [a.label[0], a.label[1], Number(a.values[height] ?? 0)] as [number, number, number])), [hexes, areas, height]);
  const heatMax = useMemo(() => Math.max(1, ...heatPoints.map(d => d[2])), [heatPoints]);
  // Hexagon clusters are ~300 m apart; area centres are kilometres apart, so their glows are wider.
  const heatR = hexes?.cells.length ? 260 : 1600;
  const oppRows = useMemo(() => rankBy(areas, 'whitespace' as Measure).slice(0, 5), [areas]);
  const momentumRows = useMemo(() => areas.filter(a => a.values.growth != null && Number(a.values.base ?? 0) >= 30)
    .map(a => ({ a, g: Number(a.values.growth) })).sort((x, y) => Math.abs(y.g) - Math.abs(x.g)).slice(0, 8), [areas]);
  const beacon = Math.max(0.12, Math.min(1, 2 ** ((13 - (vs?.zoom ?? 12)) * 0.8)));
  const leadRows = useMemo(() => {
    if (!leads?.length) return [];
    const by = new Map<string, number>();
    return leads.map(lead => {
      if (lead.lon != null && lead.lat != null) return { lead, pos: [lead.lon, lead.lat] as [number, number] };
      const a = areas.find(x => x.id === lead.area);
      if (!a) return null;
      const k = by.get(a.id) ?? 0; by.set(a.id, k + 1);
      const ang = k * 2.39996, r = 0.0012 * Math.sqrt(k + 1);             // area estimated: a small sunflower round the centre
      return { lead, pos: [a.label[0] + Math.cos(ang) * r, a.label[1] + Math.sin(ang) * r] as [number, number] };
    }).filter(Boolean) as { lead: LeadRow; pos: [number, number] }[];
  }, [leads, areas]);
  const sel = areas.find(a => a.id === selected);

  const layers = [
    new PolygonLayer<PolyRow>({
      id: 'land', data: rows, getPolygon: d => d.poly as any, filled: true, stroked: true, extruded: false,
      getFillColor: onStreets ? [0, 0, 0, 0] : t.land, getLineColor: onStreets ? [...t.pin, 90] as any : t.edge, lineWidthMinPixels: 1, pickable: false,
      updateTriggers: { getFillColor: [theme, onStreets], getLineColor: [theme, onStreets] },
    }),
    new PolygonLayer<PolyRow>({
      id: 'towers', data: rows, getPolygon: d => d.poly as any, extruded: true, wireframe: false, pickable: true, autoHighlight: true,
      highlightColor: [200, 240, 49, 90],
      getElevation: d => (hexOn ? 0 : elev(d.area)), elevationScale: scale * elevFactor,
      getFillColor: d => {
        const c = colourOf(d.area.values[colour] as number | null, breaks, scheme, theme);
        if (hexOn) return [...c, 70] as any;
        const al = Math.round(towerAlpha * lensAlpha);
        return dimmed && !dimmed.has(d.area.id) ? [...c, Math.round(al * t.dim)] as any : [...c, al] as any;
      },
      material: { ambient: 0.55, diffuse: 0.6, shininess: 8, specularColor: [40, 40, 40] },
      // Columns rise out of the ground when a scene arrives, and grow or settle when the measure changes.
      transitions: reduced ? undefined : { getElevation: { duration: 1300, easing: easeOut, enter: () => [0] }, getFillColor: { duration: 500 } },
      updateTriggers: { getElevation: [height, max, selected, hexOn], getFillColor: [colour, breaks.join(','), scheme, theme, focus.join(','), hexOn, towerAlpha, lensAlpha] },
    }),
    hexOn && new ColumnLayer<[number, number, number]>({
      id: 'hexes', data: hexes!.cells, diskResolution: 6, radius: hexes!.radius_m * 0.92, angle: 90, extruded: true, pickable: true,
      getPosition: d => [d[0], d[1]], getElevation: d => Math.sqrt(d[2] / hexMax) * 3200, elevationScale: scale,
      getFillColor: d => [...colourOf(d[2], hexBreaks, 'mama-seq', theme), 255] as any,
      material: { ambient: 0.55, diffuse: 0.6, shininess: 8, specularColor: [40, 40, 40] },
      transitions: reduced ? undefined : { getElevation: { duration: 650 } },
      updateTriggers: { getFillColor: [theme, hexBreaks.join(',')], getElevation: hexMax },
    }),
    // Heat, drawn as soft glows: a wide faint halo per cluster that overlaps its neighbours into warm patches, and a
    // brighter core. Both grow with the square root of the count, so a few big clusters don't hide the rest.
    heatOn && new ScatterplotLayer<[number, number, number]>({
      id: 'heat-halo', data: heatPoints, getPosition: d => [d[0], d[1], 20] as any, radiusUnits: 'meters', stroked: false,
      getRadius: d => heatR * (1.2 + 4.2 * Math.sqrt(d[2] / heatMax)), radiusMinPixels: 5,
      getFillColor: d => [...heatRGB(Math.sqrt(d[2] / heatMax)), Math.round(55 + 90 * Math.sqrt(d[2] / heatMax))] as any,
      updateTriggers: { getRadius: [heatMax, heatR], getFillColor: heatMax },
    }),
    heatOn && new ScatterplotLayer<[number, number, number]>({
      id: 'heat-core', data: heatPoints, getPosition: d => [d[0], d[1], 24] as any, radiusUnits: 'meters', stroked: false,
      getRadius: d => heatR * 0.5 * (0.8 + 2.2 * Math.sqrt(d[2] / heatMax)), radiusMinPixels: 2,
      getFillColor: d => [...heatRGB(Math.sqrt(d[2] / heatMax)), Math.round(150 + 105 * Math.sqrt(d[2] / heatMax))] as any,
      pickable: true, updateTriggers: { getRadius: [heatMax, heatR], getFillColor: heatMax },
    }),
    lens === 'opportunity' && oppRows.length && new LineLayer<StageArea>({
      id: 'opportunity-beams', data: oppRows,
      getSourcePosition: a => [a.label[0], a.label[1], top(a) + 10] as any,
      getTargetPosition: a => [a.label[0], a.label[1], top(a) + (2600 + 2600 * (reduced ? 0.5 : pulse)) * Math.max(0.35, scale)] as any,
      getColor: [...t.lime, 220] as any, widthUnits: 'pixels', getWidth: 5,
      updateTriggers: { getSourcePosition: [height, scale], getTargetPosition: [height, scale, pulse] },
    }),
    lens === 'momentum' && momentumRows.length && new TextLayer<{ a: StageArea; g: number }>({
      id: 'momentum', data: momentumRows, getPosition: d => [d.a.label[0], d.a.label[1], top(d.a) + 420] as any,
      getText: d => `${d.g >= 0 ? '▲' : '▼'} ${Math.abs(d.g).toFixed(0)}%`, characterSet: 'auto', fontFamily: 'Geist, system-ui, sans-serif',
      fontWeight: 700, getSize: 15, getColor: d => (d.g >= 0 ? [22, 163, 74, 255] : [220, 38, 38, 255]) as any,
      background: true, getBackgroundColor: [...t.card, 230] as any, backgroundPadding: [6, 3, 6, 3], billboard: true,
      getPixelOffset: [0, -34], updateTriggers: { getPosition: [height, scale] },
    }),
    leadRows.length && new ScatterplotLayer<{ lead: LeadRow; pos: [number, number] }>({
      id: 'lead-rings', data: leadRows, getPosition: d => [d.pos[0], d.pos[1], 4] as any, radiusUnits: 'meters',
      getRadius: d => ((d.lead.uen === p.hoverLead ? 70 : 34) + (reduced ? 0 : 22 * pulse)) * Math.max(0.5, beacon * 2), radiusMinPixels: 4, stroked: true, filled: true,
      getFillColor: d => (d.lead.uen === p.hoverLead ? [217, 70, 239, 90] : [...t.lime, 60]) as any,
      getLineColor: d => (d.lead.uen === p.hoverLead ? [217, 70, 239, 255] : [...t.lime, 230]) as any, lineWidthUnits: 'pixels', getLineWidth: 2,
      updateTriggers: { getRadius: [pulse, p.hoverLead, beacon], getFillColor: [p.hoverLead, theme], getLineColor: [p.hoverLead, theme] },
    }),
    leadRows.length && new ColumnLayer<{ lead: LeadRow; pos: [number, number] }>({
      id: 'lead-beacons', data: leadRows, getPosition: d => d.pos, diskResolution: 12, radius: 9 + 30 * beacon, extruded: true, pickable: true,
      // Tall enough to spot from the island, building-height when you are down among the streets.
      getElevation: d => (40 + d.lead.score * 8) * (d.lead.uen === p.hoverLead ? 1.5 : 1), elevationScale: beacon,
      getFillColor: d => (d.lead.uen === p.hoverLead ? [217, 70, 239, 255] : [...t.lime, 245]) as any,
      material: { ambient: 0.7, diffuse: 0.5, shininess: 20, specularColor: [80, 80, 80] },
      transitions: reduced ? undefined : { getElevation: { duration: 900, easing: easeOut, enter: () => [0] } },
      updateTriggers: { getElevation: p.hoverLead, getFillColor: [p.hoverLead, theme] },
      onClick: (info: PickingInfo) => { const d = info.object as { lead: LeadRow } | undefined; if (d) p.onLead?.(d.lead.uen); return true; },
    }),
    sel && new PathLayer({
      id: 'selected-rim', data: sel.polys.map(poly => poly[0]),
      getPath: (r: [number, number][]) => r.map(([x, y]) => [x, y, top(sel) + 6]) as any,
      getColor: t.lime, widthUnits: 'pixels', getWidth: 3.5, jointRounded: true, capRounded: true,
      updateTriggers: { getPath: [selected, height, scale] },
    }),
    haloRows.length && new ScatterplotLayer<StageArea>({
      id: 'halos', data: haloRows, getPosition: a => [a.label[0], a.label[1], top(a) + 25] as any,
      stroked: true, filled: false, radiusUnits: 'meters', getRadius: a => (300 + 260 * (reduced ? 0.5 : pulse) + Math.sqrt(a.area_km2) * 110) * Math.max(0.5, scale),
      getLineColor: [...t.lime, Math.round(255 * (reduced ? 0.9 : 1 - 0.6 * pulse))] as any, lineWidthUnits: 'pixels', getLineWidth: 2.5,
      updateTriggers: { getPosition: [height, scale], getRadius: [pulse, scale], getLineColor: [pulse, theme] },
    }),
    arcs.length && new ArcLayer({
      id: 'compare-arcs', data: arcs.map(a => ({ a, from: areas.find(x => x.id === a.from), to: areas.find(x => x.id === a.to) })).filter(d => d.from && d.to),
      getSourcePosition: (d: any) => [d.from.label[0], d.from.label[1], top(d.from) + 20], getTargetPosition: (d: any) => [d.to.label[0], d.to.label[1], top(d.to) + 20],
      getSourceColor: [...t.lime, 255] as any, getTargetColor: [...t.pin, 255] as any, getWidth: 4, widthUnits: 'pixels', getHeight: 0.6,
      updateTriggers: { getSourcePosition: [height, scale], getTargetPosition: [height, scale] },
    }),
    beamArea && new LineLayer({
      id: 'mama-beam', data: [beamArea],
      getSourcePosition: (a: StageArea) => [a.label[0], a.label[1], top(a) + 9000 * Math.max(0.4, scale)] as any,
      getTargetPosition: (a: StageArea) => [a.label[0], a.label[1], top(a) + 10] as any,
      getColor: [...t.pin, 230] as any, widthUnits: 'pixels', getWidth: 3,
      updateTriggers: { getSourcePosition: [height, scale, beam], getTargetPosition: [height, scale, beam] },
    }),
    beamArea && new ScatterplotLayer({
      id: 'mama-beam-foot', data: [beamArea], getPosition: (a: StageArea) => [a.label[0], a.label[1], top(a) + 12] as any,
      radiusUnits: 'pixels', getRadius: 7 + 4 * pulse, stroked: true, filled: true, getFillColor: [...t.pin, 200] as any, getLineColor: t.card,
      lineWidthUnits: 'pixels', getLineWidth: 2, updateTriggers: { getRadius: pulse, getPosition: [height, scale, beam] },
    }),
    pinRows.length && new ScatterplotLayer({
      id: 'pins', data: pinRows, getPosition: (d: any) => d.pos, radiusUnits: 'pixels', getRadius: 5, stroked: true,
      getFillColor: t.pin, getLineColor: t.card, lineWidthUnits: 'pixels', getLineWidth: 1.5, pickable: true,
      updateTriggers: { getFillColor: theme },
    }),
    new TextLayer<LabelRow>({
      id: 'labels', data: labels, getPosition: d => d.pos as any, getText: d => d.text, characterSet: 'auto',
      fontFamily: 'Geist, system-ui, sans-serif', fontWeight: 600, getSize: 13, lineHeight: 1.25, getColor: t.ink,
      background: true, getBackgroundColor: [...t.card, 235] as any, backgroundPadding: [8, 5, 8, 5], getBorderColor: t.edge, getBorderWidth: 1,
      getTextAnchor: 'middle', getAlignmentBaseline: 'bottom', billboard: true,
      extensions: [collision],
      ...({ collisionEnabled: true, collisionTestProps: { sizeScale: 1.25 },
        getCollisionPriority: (d: LabelRow) => (d.area.id === selected ? 1000 : (Number(d.area.values[height] ?? 0) / max) * 100) } as any),
      updateTriggers: { getPosition: [height, selected, scale], getColor: theme, getBackgroundColor: theme, getCollisionPriority: [selected, height] },
    }),
  ].filter(Boolean);

  const tooltip = useCallback((info: PickingInfo) => {
    const o: any = info.object;
    if (!o) return null;
    if (o.lead) return { text: `#${o.lead.rank} ${o.lead.name}\nFit ${o.lead.score} · ${o.lead.signals.slice(0, 4).join(' · ')}${o.lead.lon == null ? '\nposition estimated from the postal sector' : ''}`, className: 'in-tip' };
    if (o.pin) return { text: `${o.pin.name}\n${o.pin.stage}${o.pin.lon != null ? ' · building position' : o.pin.approx ? ' · area estimated' : ''}`, className: 'in-tip' };
    if (Array.isArray(o) && o.length === 3) return { text: `${o[2].toLocaleString('en-SG')} companies within about 300 m`, className: 'in-tip' };
    const a: StageArea = o.area;
    if (!a) return null;
    const hv = fmt(height, a.values[height] as number | null, { approx: a.approx, unit: true });
    const cv = colour !== height ? `\n${MEASURES[colour as Measure].label}: ${fmt(colour, a.values[colour] as number | null)}` : '';
    return { text: `${a.name} · ${a.regionName}\n${MEASURES[height as Measure].label}: ${hv}${cv}`, className: 'in-tip' };
  }, [height, colour]);

  vsRef.current = vs;
  return (
    <div className="in-deck" ref={box}>
      {streets && <div className="in-basemap" ref={mapBox} aria-hidden="true" />}
      {vs && (
        <DeckGL
          ref={deckRef}
          views={new MapView({ repeat: false, farZMultiplier: 3 } as any)}
          viewState={vs as any}
          onViewStateChange={({ viewState, interactionState }) => {
            if (interactionState && (interactionState.isDragging || interactionState.isPanning || interactionState.isRotating || interactionState.isZooming)) cancelAnimationFrame(anim.current);
            setVs(viewState as VS);
          }}
          controller={{ dragRotate: true, touchRotate: true, keyboard: { zoomSpeed: 0.5, moveSpeed: 80, rotateSpeedX: 12, rotateSpeedY: 6 } as any,
            scrollZoom: reduced ? true : { smooth: true, speed: 0.012 }, inertia: reduced ? false : 450 }}
          layers={layers as any}
          effects={[lighting]}
          getTooltip={tooltip as any}
          getCursor={({ isHovering, isDragging }) => (isDragging ? 'grabbing' : isHovering ? 'pointer' : 'grab')}
          onClick={info => {
            const a: StageArea | undefined = (info.object as any)?.area;
            if (!a) return;
            if (a.id === selected) frame([a.id]); else onSelect(a.id);
          }}
          useDevicePixels={true}
          onLoad={() => { const go = intro.current; intro.current = null; if (go) setTimeout(go, 120); }}
        />
      )}
    </div>
  );
});

export default Stage;
