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

type VS = { longitude: number; latitude: number; zoom: number; pitch: number; bearing: number; transitionDuration?: number; transitionInterpolator?: any };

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
  const fly = useCallback((target: Partial<VS>, ms = 1500) => {
    setVs(v => ({ ...(v ?? { longitude: 103.82, latitude: 1.35, zoom: 10, pitch: PITCH, bearing: BEARING }), ...target,
      transitionDuration: reduced ? 0 : ms, transitionInterpolator: reduced ? undefined : new FlyToInterpolator({ speed: 1.4 }) }));
  }, [reduced]);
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
  useEffect(() => {
    const key = `${p.sceneKey}|${size.w > 0}`;
    if (framed.current === key || !areas.length) return;
    framed.current = key;
    if (focus.length && p.camera === 'frame-focus') frame(focus, vs ? 1600 : 0); else home(vs ? 1200 : 0);
  }, [p.sceneKey, p.camera, focus, areas.length, size.w, frame, home, vs]);

  useImperativeHandle(ref, () => ({
    home: () => home(),
    frame: (ids: string[]) => frame(ids),
    rotate: (deg: number) => setVs(v => v && { ...v, bearing: v.bearing + deg, transitionDuration: reduced ? 0 : 500, transitionInterpolator: undefined }),
    tilt: (deg: number) => setVs(v => v && { ...v, pitch: Math.max(0, Math.min(70, v.pitch + deg)), transitionDuration: reduced ? 0 : 400, transitionInterpolator: undefined }),
    zoom: (d: number) => setVs(v => v && { ...v, zoom: v.zoom + d, transitionDuration: reduced ? 0 : 300, transitionInterpolator: undefined }),
    orbit: (on: boolean) => setOrbiting(on && !reduced),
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
  }), [home, frame, reduced]);

  // Panorama: +6 degrees a second, tilted to 60, until any input (spec §6.4). Off with reduced motion.
  useEffect(() => {
    p.onOrbit?.(orbiting);
    if (!orbiting) return;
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
    if ((!halos.length && !beam) || reduced) return;
    let raf = 0, last = 0;
    const tick = (now: number) => { if (now - last > 50) { last = now; setPulse((now / 2400) % 1); } raf = requestAnimationFrame(tick); };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [halos.length, beam, reduced]);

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
  const elevFactor = 1 - 0.97 * sink;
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
        return dimmed && !dimmed.has(d.area.id) ? [...c, Math.round(towerAlpha * t.dim)] as any : [...c, towerAlpha] as any;
      },
      material: { ambient: 0.55, diffuse: 0.6, shininess: 8, specularColor: [40, 40, 40] },
      transitions: reduced ? undefined : { getElevation: { duration: 650 }, getFillColor: { duration: 400 } },
      updateTriggers: { getElevation: [height, max, selected, hexOn], getFillColor: [colour, breaks.join(','), scheme, theme, focus.join(','), hexOn, towerAlpha] },
    }),
    hexOn && new ColumnLayer<[number, number, number]>({
      id: 'hexes', data: hexes!.cells, diskResolution: 6, radius: hexes!.radius_m * 0.92, angle: 90, extruded: true, pickable: true,
      getPosition: d => [d[0], d[1]], getElevation: d => Math.sqrt(d[2] / hexMax) * 3200, elevationScale: scale,
      getFillColor: d => [...colourOf(d[2], hexBreaks, 'mama-seq', theme), 255] as any,
      material: { ambient: 0.55, diffuse: 0.6, shininess: 8, specularColor: [40, 40, 40] },
      transitions: reduced ? undefined : { getElevation: { duration: 650 } },
      updateTriggers: { getFillColor: [theme, hexBreaks.join(',')], getElevation: hexMax },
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
    if (o.pin) return { text: `${o.pin.name}\n${o.pin.stage}${o.pin.lon != null ? ' · building position' : o.pin.approx ? ' · area estimated' : ''}`, className: 'in-tip' };
    if (Array.isArray(o) && o.length === 3) return { text: `${o[2].toLocaleString('en-SG')} companies within about 300 m`, className: 'in-tip' };
    const a: StageArea = o.area;
    if (!a) return null;
    const hv = fmt(height, a.values[height] as number | null, { approx: a.approx, unit: true });
    const cv = colour !== height ? `\n${MEASURES[colour as Measure].label}: ${fmt(colour, a.values[colour] as number | null)}` : '';
    return { text: `${a.name} · ${a.regionName}\n${MEASURES[height as Measure].label}: ${hv}${cv}`, className: 'in-tip' };
  }, [height, colour]);

  return (
    <div className="in-deck" ref={box}>
      {streets && <div className="in-basemap" ref={mapBox} aria-hidden="true" />}
      {vs && (
        <DeckGL
          ref={deckRef}
          views={new MapView({ repeat: false, farZMultiplier: 3 } as any)}
          viewState={vs as any}
          onViewStateChange={({ viewState }) => setVs(viewState as VS)}
          controller={{ dragRotate: true, touchRotate: true, keyboard: true, inertia: !reduced }}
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
        />
      )}
    </div>
  );
});

export default Stage;
