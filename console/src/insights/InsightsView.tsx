// 3D Insights (docs/Sales-Mama-3D-Insights-design-spec.md §3, §6, §8): a panoramic Singapore where height is
// size and colour is a second measure, with the insight stack beside it. Scenes are market_map.py data files
// (company-check/reports/map-*.json); the console never computes a market number, it only draws and asks.
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { breaksOf, classLabels, colourOf, COLOUR_MEASURES, DIVERGING, fmt, HEIGHT_MEASURES, MEASURES, money, rankBy,
  sceneOf, type GeoCollection, type MapScene, type MarketSpec, type Measure } from '../../shared/geo';
import { loadGeo, stageAreas } from './build';
import type { StageArea, StageHandle } from './types';
import { TopView } from './TopView';
import { TableView } from './TableView';
import { dwellFor, useTour, type TourStop } from './tour';
import { insightReply, parseInsight, parseMarketQuestion, type MarketAsk } from '../../shared/insightsVoice';
import { insightsSpeaker, setInsightsAskListener, setInsightsHandler } from './voiceLink';

const Stage = lazy(() => import('./Stage'));
const Face = lazy(() => import('./Face'));
/** Lower-case the first letter only, so 'Serviceable (SAM)' reads 'serviceable (SAM)'. */
const lower = (s: string) => s.charAt(0).toLowerCase() + s.slice(1);
type ViewMode = '3d' | 'top' | 'table';
interface MapFile { path: string; title: string; subtitle: string; updated: string }

const SEGMENTS: { id: string; label: string; flag: string }[] = [
  { id: 'clinics', label: 'Clinics', flag: '--segment clinics' },
  { id: 'fnb', label: 'F&B', flag: '--segment fnb' },
  { id: 'retail', label: 'Retail', flag: '--segment retail' },
  { id: 'logistics', label: 'Logistics', flag: '--segment logistics' },
  { id: 'professional_services', label: 'Professional services', flag: '--segment professional_services' },
  { id: 'education', label: 'Education', flag: '--segment education' },
  { id: 'all', label: 'All live companies', flag: '' },
];

const REGION_KEYS = ['central', 'east', 'north', 'north-east', 'west'];

export function tourPrompt(segment: string, noun: string): string {
  const flag = segment && segment !== 'all' && !segment.startsWith('ssic-') ? ` --segment ${segment}` : '';
  const file = `company-check/reports/map-${(segment || 'all').replace(/_/g, '-')}-tour.json`;
  return `Give me the market tour for ${noun}: run \`python3 scripts/market_map.py tour${flag} --out ${file}\`. Then answer with its first stop only.`;
}

export function buildPrompt(seg: { id: string; label: string; flag: string }): string {
  const file = `company-check/reports/map-${seg.id.replace(/_/g, '-')}.json`;
  return `Build the 3D market map for ${seg.label.toLowerCase()}: run \`python3 scripts/market_map.py overview ${seg.flag} --out ${file}\`.`.replace(/\s+/g, ' ')
    + ' Then answer with its first summary line only.';
}

function useResolvedTheme(theme: string): 'light' | 'dark' {
  const q = typeof window !== 'undefined' ? window.matchMedia?.('(prefers-color-scheme: dark)') : null;
  const [sys, setSys] = useState(!!q?.matches);
  useEffect(() => {
    if (!q) return;
    const on = () => setSys(q.matches);
    q.addEventListener('change', on);
    return () => q.removeEventListener('change', on);
  }, [q]);
  return theme === 'dark' || (theme === 'system' && sys) ? 'dark' : 'light';
}

function webgl2(): boolean {
  try { return !!document.createElement('canvas').getContext('webgl2'); } catch { return false; }
}

function param(k: string): string | null { return new URLSearchParams(location.search).get(k); }
function setParams(next: Record<string, string | null>) {
  const q = new URLSearchParams(location.search);
  for (const [k, v] of Object.entries(next)) { if (v == null || v === '') q.delete(k); else q.set(k, v); }
  const s = q.toString();
  history.replaceState(null, '', `${location.pathname}${s ? `?${s}` : ''}`);
}

export function InsightsView({ theme, ask, live, canAsk, voiceDock, livePanel, voiceOn, avatar }: {
  theme: string; ask: (text: string) => void; live: boolean; canAsk: boolean;
  /** Voice on the map: the orb and GO LIVE, and the live conversation panel (what you said, what Mama says). */
  voiceDock?: ReactNode; livePanel?: ReactNode; voiceOn?: boolean;
  /** The 3D Sales Mama who fronts the voice (lip-sync, moods). */
  avatar?: { feed: import('./Avatar').AvatarFeed; label: string; onTalk: () => void };
}) {
  const resolved = useResolvedTheme(theme);
  const reduced = useMemo(() => !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches, []);
  const gl = useMemo(webgl2, []);
  const [files, setFiles] = useState<MapFile[] | null>(null);
  const [path, setPath] = useState<string | null>(param('scene'));
  const [spec, setSpec] = useState<MarketSpec | null>(null);
  // The fast lane's answer: a scene computed on the spot (not a saved file), shown as "Live" in the picker.
  const [liveSpec, setLiveSpec] = useState<MarketSpec | null>(null);
  const liveSeq = useRef(0);
  const [fastBusy, setFastBusy] = useState<string | null>(null);
  const [geo, setGeo] = useState<GeoCollection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<ViewMode>(() => (param('view') as ViewMode) || (gl ? '3d' : 'top'));
  const [heightKey, setHeightKey] = useState<Measure | null>(param('h') as Measure | null);
  const [colourKey, setColourKey] = useState<Measure | null>(param('c') as Measure | null);
  const [selected, setSelected] = useState<string | null>(param('area'));
  const [showPins, setShowPins] = useState(true);
  const [showHexes, setShowHexes] = useState(false);
  // Streets: the real map underneath (OpenFreeMap), on by default; remembered per browser.
  const [streets, setStreets] = useState(() => { try { return localStorage.getItem('mama.streets') !== 'off'; } catch { return true; } });
  const [streetsStatus, setStreetsStatus] = useState('');
  useEffect(() => { try { localStorage.setItem('mama.streets', streets ? 'on' : 'off'); } catch { /* private mode */ } }, [streets]);
  const [showAvatar, setShowAvatar] = useState(() => { try { return localStorage.getItem('mama.avatar') !== 'off'; } catch { return true; } });
  useEffect(() => { try { localStorage.setItem('mama.avatar', showAvatar ? 'on' : 'off'); } catch { /* private mode */ } }, [showAvatar]);
  const [asked, setAsked] = useState(false);
  const stage = useRef<StageHandle>(null);
  const [orbit, setOrbit] = useState(false);
  const [tourFocus, setTourFocus] = useState<string[] | null>(null);
  const [tourHalos, setTourHalos] = useState<string[] | null>(null);
  const [autoTour, setAutoTour] = useState(false);
  const before = useRef<{ h: Measure | null; c: Measure | null } | null>(null);
  const [beam, setBeam] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  useEffect(() => { if (!notice) return; const id = setTimeout(() => setNotice(null), 5000); return () => clearTimeout(id); }, [notice]);
  // The Mama Beam stays while Sales Mama is speaking about the area, then fades (at most 10 s).
  const pointAt = useCallback((id: string | null) => {
    setBeam(id);
    if (!id) return;
    const t0 = Date.now();
    const iv = setInterval(() => {
      const sp = insightsSpeaker();
      if (Date.now() - t0 > 10_000 || (Date.now() - t0 > 1500 && !sp?.speaking())) { clearInterval(iv); setBeam(b => (b === id ? null : b)); }
    }, 300);
  }, []);

  const loadFiles = useCallback(async (pickNewest = false) => {
    try {
      const all = await fetch('/api/reports').then(r => r.json()) as (MapFile & { kind: string })[];
      const maps = all.filter(r => r.kind === 'map');
      setFiles(maps);
      setPath(p => (pickNewest || !p || !maps.some(m => m.path === p) ? maps[0]?.path ?? null : p));
    } catch (e) { setError(String(e)); }
  }, []);
  useEffect(() => { void loadFiles(); }, [loadFiles]);
  useEffect(() => { loadGeo().then(setGeo).catch(e => setError(String(e))); }, []);
  useEffect(() => {
    if (!path) { setSpec(null); return; }
    if (path === 'live') { if (liveSpec) setSpec(liveSpec); return; }
    setParams({ scene: path });
    fetch(`/api/data?path=${encodeURIComponent(path)}`).then(async r => (r.ok ? r.json() : Promise.reject(new Error(await r.text()))))
      .then(d => { setSpec(d); setError(null); }).catch(e => setError(String(e)));
  }, [path, liveSpec]);
  // A question spoken on the map: open the scene that comes back.
  useEffect(() => { setInsightsAskListener(() => setAsked(true)); return () => setInsightsAskListener(null); }, []);
  // A map Sales Mama was asked to build appears as soon as the run ends.
  const wasLive = useRef(live);
  useEffect(() => {
    if (wasLive.current && !live && asked) { setAsked(false); void loadFiles(true); }
    wasLive.current = live;
  }, [live, asked, loadFiles]);

  const scene: MapScene | null = useMemo(() => sceneOf(spec), [spec]);
  const height: Measure = heightKey ?? scene?.height.key ?? 'base';
  const colour: Measure = colourKey ?? scene?.colour.key ?? 'growth';
  useEffect(() => { setParams({ h: heightKey, c: colourKey, view, area: selected }); }, [heightKey, colourKey, view, selected]);

  const areas = useMemo<StageArea[]>(() => (scene && geo ? stageAreas(scene, geo) : []), [scene, geo]);

  const breaks = useMemo(() => (scene && colour === scene.colour.key ? scene.colour.breaks : breaksOf(areas.map(a => a.values[colour] as number | null))),
    [scene, colour, areas]);
  const scheme = DIVERGING.has(colour) ? 'mama-div' : 'mama-seq';
  const sel = areas.find(a => a.id === selected) ?? null;
  const rank = useMemo(() => rankBy(areas, height).map(a => a.id), [areas, height]);

  const doAsk = useCallback((text: string) => { if (!canAsk) return; setAsked(true); ask(text); }, [ask, canAsk]);

  // The fast lane: a market question the map understands is answered by market_map.py in about a second; the
  // scene opens as "Live" and Mama speaks the script's first summary line. Anything else goes to Sales Mama.
  const fastAsk = useCallback(async (q: MarketAsk, fallbackText?: string) => {
    setFastBusy(q.say);
    try {
      const res = await fetch('/api/market', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(q) });
      if (!res.ok) throw new Error(await res.text());
      const d = await res.json() as MarketSpec;
      liveSeq.current++;
      setLiveSpec(d); setPath('live'); setSelected(null); setHeightKey(null); setColourKey(null);
      const sp = insightsSpeaker(), line = d.summary?.[0];
      if (sp?.enabled() && line) sp.say(line, `fast-${liveSeq.current}`);
      if (q.cmd === 'tour') { before.current = null; setAutoTour(true); }
    } catch (e) {
      if (fallbackText) doAsk(fallbackText);
      else setNotice(`The map couldn't answer that: ${String((e as Error).message ?? e).slice(0, 120)}`);
    } finally { setFastBusy(null); }
  }, [doAsk]);   // eslint-disable-line react-hooks/exhaustive-deps
  const fastRef = useRef(fastAsk);
  fastRef.current = fastAsk;
  /** Buttons and spoken questions: the fast lane when the map understands it, Sales Mama otherwise. */
  const askOrFast = useCallback((text: string) => {
    const sc = voiceState.current.scene, ar = voiceState.current.areas;
    const m = sc && ar.length ? parseMarketQuestion(text, { areas: ar, regions: sc.regions }, sc.segment) : null;
    if (m) void fastRef.current(m, text); else doAsk(text);
  }, [doAsk]);

  // The Market Tour: each stop sets the measures, the focus and the camera; the end puts the view back.
  const onStop = useCallback((st: TourStop, i: number) => {
    setHeightKey(st.height); setColourKey(st.colour); setTourFocus(st.focus); setTourHalos(st.halos);
    setSelected(st.focus.length === 1 ? st.focus[0] : null);
    stage.current?.orbit(false);
    // The camera starts its flight as Sales Mama starts the sentence (spec §7.3), and the beam marks the place.
    const sp = insightsSpeaker();
    if (sp?.enabled()) sp.say(st.text, `tour-${i}-${Date.now()}`);
    if (st.camera === 'island' || !st.focus.length) stage.current?.home(); else stage.current?.frame(st.focus);
    pointAt(st.focus.length ? st.focus[0] : null);
  }, [pointAt]);
  const onEnd = useCallback(() => {
    setTourFocus(null); setTourHalos(null); setSelected(null); setBeam(null);
    if (before.current) { setHeightKey(before.current.h); setColourKey(before.current.c); before.current = null; }
    stage.current?.home();
  }, []);
  const { tour, start: startTour, end: endTour, next: nextStop, prev: prevStop, toggle: pauseTour } = useTour(scene?.story, reduced, onStop, onEnd,
    () => !!insightsSpeaker()?.speaking());
  const beginTour = useCallback((mayAsk = true) => {
    if (scene?.story?.length) { before.current = { h: heightKey, c: colourKey }; if (view === 'table') setView(gl ? '3d' : 'top'); startTour(); return; }
    const noun = scene ? scene.title.replace(/^.*?: /, '') : '';
    const existing = noun ? (files ?? []).find(f => f.title === `Market tour: ${noun}`) : undefined;
    if (existing) { setAutoTour(true); setPath(existing.path); return; }
    if (!mayAsk) { setNotice('This map has no tour yet. Press Market tour to ask Sales Mama for one.'); return; }
    if (scene) { setAutoTour(true); doAsk(tourPrompt(scene.segment, scene.title.replace(/^Singapore market: |^.*?: /, ''))); }
  }, [scene, files, heightKey, colourKey, view, gl, startTour, doAsk]);
  useEffect(() => {
    if (autoTour && scene?.story?.length && !tour) { setAutoTour(false); before.current = { h: heightKey, c: colourKey }; startTour(); }
  }, [autoTour, scene, tour, startTour]);   // eslint-disable-line react-hooks/exhaustive-deps
  const toggleOrbit = useCallback(() => { if (!reduced) stage.current?.orbit(!orbit); }, [orbit, reduced]);
  const flyRegion = useCallback((n: number) => {
    const r = REGION_KEYS[n];
    const ids = areas.filter(a => a.region === r).map(a => a.id);
    if (ids.length) { setView(v => (v === 'table' ? (gl ? '3d' : 'top') : v)); stage.current?.frame(ids); }
  }, [areas, gl]);

  // Keyboard (spec §6.5): Q/E rotate, W/S tilt, 0 island, T top, Tab table, A accounts, Esc deselect. Arrows and +/- are deck.gl's own.
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (e.metaKey || e.ctrlKey || e.altKey || (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName)))) return;
      const k = e.key.toLowerCase();
      if (k === 'q') stage.current?.rotate(-20);
      else if (k === 'e') stage.current?.rotate(20);
      else if (k === 'w') stage.current?.tilt(8);
      else if (k === 's') stage.current?.tilt(-8);
      else if (k === '0') { setView(v => (v === 'table' ? v : '3d')); stage.current?.home(); }
      else if (k === 't') setView(v => (v === 'top' ? '3d' : 'top'));
      else if (k === 'a') setShowPins(v => !v);
      else if (k === 'm') setShowAvatar(v => !v);
      else if (k === 'b') setStreets(v => !v);
      else if (k === 'h') { if (voiceState.current.scene?.hexes?.cells.length) { setView(v => (v === '3d' || !gl ? v : '3d')); setShowHexes(v => !v); } }
      else if (k === 'p') toggleOrbit();
      else if (k === 'g') { if (tour) endTour(); else beginTour(false); }
      else if (/^[1-5]$/.test(k)) flyRegion(Number(k) - 1);
      else if (tour && (k === '.' || k === '>')) nextStop();
      else if (tour && (k === ',' || k === '<')) prevStop();
      else if (tour && k === ' ') pauseTour();
      else if (k === 'escape' && tour) endTour();
      else if (k === 'escape' && selected) setSelected(null);
      else if (k === '[' || k === ']') {
        const i = selected ? rank.indexOf(selected) : -1;
        const n = rank[(i + (k === ']' ? 1 : rank.length - 1) + rank.length) % rank.length];
        if (n) { setSelected(n); stage.current?.frame([n]); }
      } else return;
      e.preventDefault();
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, [selected, rank, tour, toggleOrbit, beginTour, endTour, flyRegion, nextStop, prevStop, pauseTour]);

  const selectArea = useCallback((id: string | null) => setSelected(id), []);

  // Voice (spec §7.1): map phrases run here first; anything else goes on to Sales Mama as a question.
  const voiceState = useRef({ scene, areas, height, tour, view });
  voiceState.current = { scene, areas, height, tour, view };
  useEffect(() => {
    setInsightsHandler(text => {
      const { scene: sc, areas: ar, height: h, tour: tr, view: vw } = voiceState.current;
      if (!sc || !ar.length) return null;
      const a = parseInsight(text, { areas: ar, regions: sc.regions }, { tour: !!tr });
      if (!a) {
        const m = parseMarketQuestion(text, { areas: ar, regions: sc.regions }, sc.segment);
        if (!m) return null;                                   // a real question: Sales Mama answers it
        void fastRef.current(m, text);
        return { reply: '' };                                  // Mama speaks the script's own summary when it lands
      }
      const to3d = () => setView(v => (v === 'table' ? (gl ? '3d' : 'top') : v));
      switch (a.kind) {
        case 'island': to3d(); setSelected(null); stage.current?.home(); break;
        case 'fly': to3d(); setSelected(a.area); stage.current?.frame(a.ids); pointAt(a.area ?? null); break;
        case 'zoom': stage.current?.zoom(a.d); break;
        case 'rotate': stage.current?.rotate(a.deg); break;
        case 'tilt': stage.current?.tilt(a.deg); break;
        case 'view': setView(a.view === '3d' && !gl ? 'top' : a.view); break;
        case 'orbit': if (vw !== '3d') setView('3d'); setTimeout(() => stage.current?.orbit(a.on), vw === '3d' ? 0 : 400); break;
        case 'height': setHeightKey(a.key); break;
        case 'colour': setColourKey(a.key); break;
        case 'pins': setShowPins(a.on); break;
        case 'hexes':
          if (!sc.hexes?.cells.length) return { reply: 'This map has no building positions yet. Ask Sales Mama to geocode the segment.' };
          if (gl) setView('3d'); setShowHexes(a.on); break;
        case 'tour':
          if (a.act === 'start') beginTour();
          else if (a.act === 'next') nextStop();
          else if (a.act === 'prev') prevStop();
          else if (a.act === 'end') { insightsSpeaker()?.stop(); endTour(); }
          else pauseTour();
          break;
        default: break;
      }
      const noun = sc.title.replace(/^.*?: /, '');
      return { reply: insightReply(a, { noun, height: h, value: id => {
        const x = ar.find(z => z.id === id);
        return x ? { v: (x.values[h] as number | null) ?? null, approx: x.approx } : null;
      } }) };
    });
    return () => setInsightsHandler(null);
  }, [gl, beginTour, nextStop, prevStop, endTour, pauseTour, pointAt]);
  const announce = sel ? `${sel.name}, ${fmt(height, sel.values[height] as number | null, { approx: sel.approx, unit: true })}, rank ${rank.indexOf(sel.id) + 1} of ${rank.length}` : '';

  if (files && !files.length && !liveSpec) return <Empty canAsk={canAsk} live={(live && asked) || !!fastBusy} onAsk={askOrFast} error={error} />;
  return (
    <section className="insights" aria-label="3D Insights">
      <div className="in-main">
        <header className="in-bar">
          {voiceDock && <div className="in-voice" aria-label="Talk to Sales Mama about the map">{voiceDock}</div>}
          <div className="in-title">
            <span className="in-eyebrow">3D Insights · Singapore</span>
            <select className="in-scene" value={path ?? ''} onChange={e => { setPath(e.target.value); setSelected(null); }} aria-label="Market map">
              {liveSpec && <option value="live">● Live: {liveSpec.title}</option>}
              {(files ?? []).map(f => <option key={f.path} value={f.path}>{f.title}</option>)}
            </select>
          </div>
          <label className="in-pick">Height
            <select value={height} onChange={e => setHeightKey(e.target.value as Measure)}>
              {[...new Set<Measure>([height, ...HEIGHT_MEASURES])].map(k => <option key={k} value={k}>{MEASURES[k].label}</option>)}
            </select>
          </label>
          <label className="in-pick">Colour
            <select value={colour} onChange={e => setColourKey(e.target.value as Measure)}>
              {[...new Set<Measure>([colour, ...COLOUR_MEASURES])].map(k => <option key={k} value={k}>{MEASURES[k].label}</option>)}
            </select>
          </label>
          <div className="in-motion" role="group" aria-label="Motion">
            <button type="button" className={tour ? 'on' : ''} aria-pressed={!!tour} disabled={!scene || (!scene.story?.length && !canAsk)}
              onClick={() => (tour ? endTour() : beginTour())} title="Market tour (G)">{tour ? 'End tour' : 'Market tour'}</button>
            {scene?.hexes?.cells.length ? (
              <button type="button" className={showHexes ? 'on' : ''} aria-pressed={showHexes} disabled={view !== '3d' || !gl}
                onClick={() => setShowHexes(v => !v)} title={`Building level (H): ${scene.hexes.coverage_pct}% of companies have a building position`}>Buildings</button>
            ) : null}
            <button type="button" className={streets ? 'on' : ''} aria-pressed={streets} disabled={view !== '3d' || !gl}
              onClick={() => setStreets(v => !v)} title={`Real map underneath (B)${streetsStatus.startsWith('offline') ? `: ${streetsStatus}` : ''}`}>Streets</button>
            <button type="button" disabled={!scene || !spec} title="Download a page with the 3D view, the flat map, the table and how it was computed"
              onClick={async () => {
                if (!scene || !spec) return;
                const { downloadShare } = await import('./share');
                downloadShare({ spec, scene, areas, height, colour, breaks, scheme, png: view === '3d' ? stage.current?.snapshot() ?? null : null, file: path });
              }}>Share</button>
            <button type="button" className={orbit ? 'on' : ''} aria-pressed={orbit} disabled={view !== '3d' || !gl || reduced}
              onClick={toggleOrbit} title={reduced ? 'Off: your system asks for reduced motion' : 'Panorama (P)'}>Panorama</button>
          </div>
          <div className="in-seg" role="group" aria-label="View">
            {(['3d', 'top', 'table'] as ViewMode[]).map(v => (
              <button key={v} type="button" className={view === v ? 'on' : ''} aria-pressed={view === v} disabled={v === '3d' && !gl}
                title={v === '3d' && !gl ? 'WebGL2 is not available in this browser' : undefined} onClick={() => setView(v)}>
                {v === '3d' ? '3D' : v === 'top' ? 'Top' : 'Table'}
              </button>
            ))}
          </div>
        </header>

        <div className={`in-stage v-${view}`}>
          {!scene || !areas.length ? <div className="in-loading" aria-live="polite">{error ?? 'Loading the market map…'}</div>
            : view === 'table' ? <TableView areas={areas} height={height} colour={colour} selected={selected} onSelect={selectArea} />
            : view === 'top' || !gl ? <TopView areas={areas} height={height} colour={colour} breaks={breaks} scheme={scheme} theme={resolved} selected={selected} onSelect={selectArea} halos={tourHalos ?? scene.halos} />
            : (
              <Suspense fallback={<div className="in-loading">Loading 3D…</div>}>
                <Stage ref={stage} sceneKey={path === 'live' ? `live:${liveSeq.current}` : path ?? ''} areas={areas} height={height} colour={colour} breaks={breaks} scheme={scheme} theme={resolved}
                  selected={selected} onSelect={selectArea} focus={tourFocus ?? scene.focus} camera={scene.camera} halos={tourHalos ?? scene.halos} pins={scene.accounts}
                  arcs={tour ? [] : scene.arcs ?? []} showPins={showPins} reduced={reduced} onOrbit={setOrbit} beam={beam}
                  hexes={scene.hexes ?? null} showHexes={showHexes} streets={streets} onStreets={setStreetsStatus} />
              </Suspense>
            )}
          {tour && <TourCaption tour={tour} reduced={reduced} onPrev={prevStop} onNext={nextStop} onPause={pauseTour} onEnd={endTour} />}
          {scene && view !== 'table' && !tour && <Legend height={height} colour={colour} breaks={breaks} scheme={scheme} theme={resolved} approxPct={scene.method.approx_pct}
            halos={scene.halos.length > 0} pins={showPins && scene.accounts.length > 0} hexes={showHexes && view === '3d' ? scene.hexes ?? null : null} />}
          {view === '3d' && gl && scene && (
            <div className="in-cam" role="group" aria-label="Camera">
              <button type="button" onClick={() => stage.current?.rotate(-20)} title="Rotate left (Q)" aria-label="Rotate left">⟲</button>
              <button type="button" onClick={() => stage.current?.rotate(20)} title="Rotate right (E)" aria-label="Rotate right">⟳</button>
              <button type="button" onClick={() => stage.current?.tilt(8)} title="Tilt up (W)" aria-label="Tilt up">W</button>
              <button type="button" onClick={() => stage.current?.tilt(-8)} title="Tilt down (S)" aria-label="Tilt down">S</button>
              <button type="button" onClick={() => stage.current?.home()} title="Whole island (0)" aria-label="Whole island">0</button>
            </div>
          )}
          <div className="sr-only" aria-live="polite">{announce}</div>
          {streets && view === '3d' && gl && <div className="in-attrib">© OpenFreeMap © OpenMapTiles © OpenStreetMap contributors</div>}
          {voiceOn && livePanel ? <div className="in-live">{livePanel}</div> : null}
          {avatar && gl && showAvatar && view !== 'table' && (
            <Suspense fallback={null}>
              <Face feed={avatar.feed} label={avatar.label} onTalk={avatar.onTalk} reduced={reduced} lookLeft={!!beam} active={!!voiceOn} />
            </Suspense>
          )}
          {voiceOn && !live && !tour && <div className="in-voice-hint">Say: “fly to Tampines”, “compare the East and the West”, “size the IT Care market”, “start the tour”</div>}
          {notice && <div className="in-notice" role="status">{notice}</div>}
        </div>
      </div>
      {spec && scene && <Stack spec={spec} scene={scene} sel={sel} height={height} rank={rank} canAsk={canAsk} onAsk={askOrFast} working={(live && asked) || !!fastBusy}
        onClear={() => setSelected(null)} onFocus={id => { setSelected(id); stage.current?.frame([id]); }} areas={areas} />}
    </section>
  );
}

function Legend({ height, colour, breaks, scheme, theme, approxPct, halos, pins, hexes }: {
  height: Measure; colour: Measure; breaks: number[]; scheme: 'mama-seq' | 'mama-div'; theme: 'light' | 'dark'; approxPct: number; halos: boolean; pins: boolean;
  hexes: MapScene['hexes'] | null;
}) {
  if (hexes) return (
    <div className="in-legend" aria-label="Legend">
      <div className="lg-row"><b>Buildings</b> companies within about 300 m, one hexagon each <span className="lg-dim">(square-root height, violet = more)</span></div>
      <div className="lg-row lg-dim"><span>{hexes.coverage_pct}% of these companies have a building position (open data{hexes.coverage_pct > 60 ? ' and OneMap' : ''}); cells under {hexes.min_n} are hidden.</span></div>
      <div className="lg-row lg-dim"><span>Pale shapes underneath: the planning areas, coloured by {MEASURES[colour].label.toLowerCase()}.</span></div>
    </div>
  );
  const labels = classLabels(colour, breaks);
  const swatch = (i: number) => {
    const probe = i === 0 ? (breaks[0] ?? 0) - 1 : breaks[i - 1];
    return `rgb(${colourOf(probe, breaks, scheme, theme).join(',')})`;
  };
  return (
    <div className="in-legend" aria-label="Legend">
      <div className="lg-row"><b>Height</b> {MEASURES[height].label} <span className="lg-dim">(square-root scale)</span></div>
      <div className="lg-row"><b>Colour</b> {MEASURES[colour].label}</div>
      <div className="lg-sw">
        {labels.map((l, i) => <span key={l + i}><i style={{ background: swatch(i) }} />{l}</span>)}
        <span><i className="lg-none" />no value</span>
      </div>
      <div className="lg-row lg-dim">
        {halos && <span className="lg-halo">◯ whitespace</span>}{pins && <span className="lg-pin">● your accounts</span>}
        <span>≈ estimated area count ({approxPct}% of placements)</span>
      </div>
    </div>
  );
}

function Stack({ spec, scene, sel, height, rank, canAsk, onAsk, working, onClear, onFocus, areas }: {
  spec: MarketSpec; scene: MapScene; sel: StageArea | null; height: Measure; rank: string[]; canAsk: boolean; onAsk: (t: string) => void;
  working: boolean; onClear: () => void; onFocus: (id: string) => void; areas: StageArea[];
}) {
  const head = spec.sections?.overview?.kind === 'metrics' ? (spec.sections.overview.items as any[]) : null;
  const next = Object.values(spec.sections ?? {}).flatMap((s: any) => (Array.isArray(s?.next) ? s.next : [])) as { label: string; prompt: string }[];
  const top = rankBy(areas, height).slice(0, 5);
  const stats = Object.entries(spec.sections ?? {}).filter(([, s]: [string, any]) => s?.kind === 'stat') as [string, any][];
  const noun = scene.title.replace(/^Singapore market: /, '');
  return (
    <aside className="in-stack" aria-label="Insights">
      <div className="in-card in-lead">
        <h2>{spec.title}</h2>
        {spec.summary.map((s, i) => <p key={i} className={i === 0 ? 'lead' : ''}>{s}</p>)}
        {working && <p className="in-working" aria-live="polite">Sales Mama is working on it…</p>}
      </div>
      {head && (
        <div className="in-card in-kpis">
          {head.filter(h => h.value != null).slice(0, 6).map(h => (
            <div key={h.key} className="kpi"><b>{typeof h.value === 'number' ? (String(h.unit ?? '').startsWith('S$') ? money(h.value) : h.value.toLocaleString('en-SG')) : h.value}{h.unit === '%' ? '%' : ''}</b>
              <span>{h.label}</span>{h.note && <small>{h.note}</small>}</div>
          ))}
        </div>
      )}
      {stats.map(([k, st]) => <StatCard key={k} st={st} />)}
      {sel ? (
        <div className="in-card in-area">
          <div className="in-area-h">
            <h3>{sel.name}{sel.approx && <span className="in-approx" title="Some of this count is estimated from the postal sector">≈</span>}</h3>
            <button type="button" className="in-x" onClick={onClear} aria-label="Clear selection">×</button>
          </div>
          <p className="in-sub">{sel.regionName} region · rank {rank.indexOf(sel.id) + 1} of {rank.length} by {lower(MEASURES[height].label)} · {sel.area_km2} km²</p>
          <dl>
            {(['base', 'addressable', 'density', 'growth', 'age', 'ontime', 'hubs', 'accounts', 'whitespace', 'penetration'] as Measure[]).map(k => (
              <div key={k}><dt>{MEASURES[k].label}</dt><dd>{fmt(k, sel.values[k] as number | null, { approx: sel.approx && (k === 'base' || k === 'addressable'), unit: true })}</dd></div>
            ))}
          </dl>
          <button type="button" className="in-ask" disabled={!canAsk} onClick={() => onAsk(`Tell me about ${sel.name} on the market map for ${noun}: what stands out and where should we focus?`)}>
            Ask Sales Mama about {sel.name}</button>
        </div>
      ) : (
        <div className="in-card in-toplist">
          <h3>Biggest by {lower(MEASURES[height].label)}</h3>
          <ol>{top.map(a => (
            <li key={a.id}><button type="button" onClick={() => onFocus(a.id)}><span>{a.name}</span><b>{fmt(height, a.values[height] as number | null, { approx: a.approx })}</b></button></li>
          ))}</ol>
          <p className="in-hint">Click a tower, or press ] and [ to step through the areas.</p>
        </div>
      )}
      {next.length > 0 && (
        <div className="in-card in-next">
          <h3>Ask next</h3>
          {next.slice(0, 3).map(n => <button key={n.label} type="button" disabled={!canAsk} onClick={() => onAsk(n.prompt)}>{n.label}</button>)}
        </div>
      )}
      <details className="in-card in-how">
        <summary>How this was computed</summary>
        <p>{scene.method.note}</p>
        <ul>{Object.entries(scene.method.definitions).map(([k, v]) => <li key={k}><b>{MEASURES[k as Measure]?.label ?? k}.</b> {v}</li>)}</ul>
        <p>Placement: {Object.entries(scene.method.placement).map(([k, v]) => `${k} ${v.toLocaleString('en-SG')}`).join(' · ')}
          {scene.method.excluded_hubs ? ` · ${scene.method.excluded_hubs.toLocaleString('en-SG')} at registration hubs left out` : ''}.</p>
        <p className="in-src">Data as of {spec.as_of}. {spec.licence}</p>
      </details>
    </aside>
  );
}

/** The tour caption: the stop's sentence, where we are, and the controls (spec §2 Market Tour). */
function TourCaption({ tour, reduced, onPrev, onNext, onPause, onEnd }: {
  tour: { stops: TourStop[]; index: number; playing: boolean }; reduced: boolean; onPrev: () => void; onNext: () => void; onPause: () => void; onEnd: () => void;
}) {
  const st = tour.stops[tour.index];
  return (
    <div className="in-tour" role="region" aria-label="Market tour" aria-live="polite">
      <div className="in-tour-h">
        <span className="in-eyebrow">Market tour · {tour.index + 1} of {tour.stops.length}</span>
        <span className="in-tour-dots" aria-hidden="true">{tour.stops.map((_, i) => <i key={i} className={i < tour.index ? 'done' : i === tour.index ? 'on' : ''} />)}</span>
      </div>
      <h3>{st.title}</h3>
      <p>{st.text}</p>
      {st.rule && <p className="in-tour-rule">Rule: {st.rule}.</p>}
      {tour.playing && <div className="in-tour-bar" key={tour.index} style={{ animationDuration: `${dwellFor(st, reduced)}s` }} />}
      <div className="in-tour-c">
        <button type="button" onClick={onPrev} disabled={tour.index === 0} aria-label="Previous stop">Back</button>
        <button type="button" onClick={onPause} aria-label={tour.playing ? 'Pause' : 'Play'}>{tour.playing ? 'Pause' : 'Play'}</button>
        <button type="button" onClick={onNext} aria-label="Next stop">{tour.index === tour.stops.length - 1 ? 'Finish' : 'Next'}</button>
        <button type="button" onClick={onEnd} className="x" aria-label="End tour">End</button>
      </div>
    </div>
  );
}

/** One statistical result in plain words, with its method, n and interval underneath (spec §4.5). */
function StatCard({ st }: { st: any }) {
  const tone = st.verdict === 'too-few' || st.verdict === 'could-be-chance' || st.verdict === 'no-difference' || st.verdict === 'none' ? 'muted' : 'strong';
  const n = Array.isArray(st.n) ? st.n.map((x: number) => x.toLocaleString('en-SG')).join(' and ') : typeof st.n === 'number' ? st.n.toLocaleString('en-SG') : '';
  const p = typeof st.p === 'number' ? (st.p < 0.001 ? 'p < 0.001' : `p ${st.p}`) : '';
  const ci = Array.isArray(st.ci) ? `interval ${st.ci[0]} to ${st.ci[1]}` : '';
  return (
    <div className={`in-card in-stat t-${tone}`}>
      <span className="in-eyebrow">{st.title}</span>
      <p className="in-stat-t">{st.text}</p>
      <p className="in-stat-m">{[st.method, n && `n ${n}`, ci, p].filter(Boolean).join(' · ')}</p>
    </div>
  );
}

function Empty({ canAsk, live, onAsk, error }: { canAsk: boolean; live: boolean; onAsk: (t: string) => void; error: string | null }) {
  return (
    <section className="insights in-empty-wrap" aria-label="3D Insights">
      <div className="in-empty">
        <span className="in-eyebrow">3D Insights · Singapore</span>
        <h1>See the whole market in 3D</h1>
        <p>Pick a segment. Sales Mama builds the map from the registry index on this laptop: 55 planning areas, where height is the number of companies
          and colour shows how fast new ones are registering.</p>
        <div className="in-empty-segs">
          {SEGMENTS.map(s => <button key={s.id} type="button" disabled={!canAsk || live} onClick={() => onAsk(buildPrompt(s))}>{s.label}</button>)}
        </div>
        {live && <p className="in-working" aria-live="polite">Sales Mama is building the map…</p>}
        {error && <p className="in-err">{error}</p>}
      </div>
    </section>
  );
}

export default InsightsView;
