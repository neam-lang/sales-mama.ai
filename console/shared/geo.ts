// 3D Insights (docs/Sales-Mama-3D-Insights-design-spec.md): the map3d data shape written by
// scripts/market_map.py, plus pure helpers for the scene: polygon maths, class breaks, colour classes,
// area-name matching and number formatting. No DOM, no WebGL: tested in test/geo.test.ts.

export type Measure = 'base' | 'addressable' | 'density' | 'growth' | 'age' | 'ontime' | 'accounts' | 'customers'
  | 'penetration' | 'coverage' | 'whitespace' | 'hubs' | 'tam' | 'sam' | 'hotspot';

export const MEASURES: Record<Measure, { label: string; unit: string; pct?: boolean }> = {
  base: { label: 'Live companies', unit: 'companies' },
  addressable: { label: 'Addressable', unit: 'companies' },
  density: { label: 'Companies per km²', unit: 'per km²' },
  growth: { label: 'New registrations vs prior year', unit: '%', pct: true },
  age: { label: 'Median age', unit: 'yrs' },
  ontime: { label: 'Filing on time', unit: '%', pct: true },
  accounts: { label: 'Our accounts', unit: 'accounts' },
  customers: { label: 'Customers', unit: 'accounts' },
  penetration: { label: 'Penetration', unit: '%', pct: true },
  coverage: { label: 'Coverage', unit: '%', pct: true },
  whitespace: { label: 'Whitespace', unit: 'companies' },
  hubs: { label: 'At registration hubs', unit: '%', pct: true },
  tam: { label: 'Market size (TAM)', unit: 'S$ / yr' },
  sam: { label: 'Serviceable (SAM)', unit: 'S$ / yr' },
  hotspot: { label: 'Hot spot score (Gi*)', unit: 'z' },
};
/** Measures that make sense as tower height (counts and densities, never rates). */
export const HEIGHT_MEASURES: Measure[] = ['base', 'addressable', 'density', 'whitespace', 'accounts'];
export const COLOUR_MEASURES: Measure[] = ['growth', 'age', 'ontime', 'hubs', 'penetration', 'coverage', 'density', 'base'];
export const DIVERGING = new Set<Measure>(['growth', 'hotspot']);

export interface MapArea { id: string; name: string; region: string; area_km2: number; values: Partial<Record<Measure, number | null>>; approx: boolean }
export interface MapPin { account: string; name: string; stage: string; area: string; approx: boolean; lon?: number; lat?: number }
/** Building-level counts (Phase 3D-6): ~300 m hexagons, cells under min_n left out. */
export interface HexBins { radius_m: number; min_n: number; cells: [number, number, number][]; coverage_pct: number }
export interface MapScene {
  kind: 'map3d'; title: string; segment: string;
  height: { key: Measure; label: string; unit: string };
  colour: { key: Measure; label: string; unit: string; breaks: number[]; scheme: 'mama-seq' | 'mama-div' };
  areas: MapArea[]; regions: { id: string; name: string }[];
  focus: string[]; camera: 'island' | 'frame-focus' | 'top'; halos: string[]; accounts: MapPin[];
  arcs?: { from: string; to: string; label: string; verdict: string }[];
  hexes?: HexBins | null;
  story?: StoryStop[];
  method: { placement: Record<string, number>; approx_pct: number; excluded_hubs: number; definitions: Record<string, string>; note: string };
}
/** An analytics lens: a way of looking at the same areas (spec §6, lenses). */
export type Lens = 'size' | 'heat' | 'opportunity' | 'momentum';
/** One chapter of the Market Tour story: the script's sentence, its headline figure, a lens and a camera. */
export interface StoryStop {
  title: string; text: string; camera: 'island' | 'frame-focus'; focus: string[]; height: Measure; colour: Measure; halos: string[]; rule?: string;
  lens?: Lens; figure?: { value: number; label: string; unit?: string };
  /** The closing chapter: narrow this area down to leads. */
  leads?: { area: string };
}
/** One company on a lead shortlist (market_map.py leads): registry facts and a 0-100 fit score. */
export interface LeadRow {
  rank: number; uen: string; name: string; ssic: string; ssic_desc: string; registered: string; annual_return: string; officers: number;
  postal: string; area: string; area_name: string; score: number; signals: string[]; approx: boolean; lon?: number; lat?: number;
}
export interface LeadsResult {
  area: string; area_ids: string[]; segment: string; noun: string; score_rule: string; saved?: string;
  funnel: { key: string; label: string; n: number; note: string }[];
  rows: LeadRow[];
}
export interface MarketSpec {
  title: string; summary: string[]; as_of?: string; licence?: string; order: string[];
  sections: Record<string, any>;
  /** market_map.py leads: the funnel and the shortlist. */
  leads?: LeadsResult;
}

/** The map3d section of a market_map.py file, or null when the file is something else. */
export function sceneOf(spec: unknown): MapScene | null {
  const s = spec as MarketSpec | null;
  if (!s || typeof s !== 'object' || !s.sections) return null;
  const m = Object.values(s.sections).find((x: any) => x && x.kind === 'map3d') as MapScene | undefined;
  return m && Array.isArray(m.areas) ? m : null;
}

// ---------------------------------------------------------------------------------------------
// Geometry (lon/lat degrees; Singapore is small enough for a flat approximation)
// ---------------------------------------------------------------------------------------------
export type Ring = [number, number][];
export type Poly = Ring[];
export interface GeoFeature { type: 'Feature'; properties: { id: string; name: string; code: string; region: string; region_name: string; area_km2: number };
  geometry: { type: 'Polygon'; coordinates: Poly } | { type: 'MultiPolygon'; coordinates: Poly[] } }
export interface GeoCollection { type: 'FeatureCollection'; features: GeoFeature[] }

export function polysOf(f: GeoFeature): Poly[] {
  return f.geometry.type === 'Polygon' ? [f.geometry.coordinates] : f.geometry.coordinates;
}

export type BBox = [number, number, number, number];
export function bboxOf(polys: Poly[]): BBox {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const p of polys) for (const [x, y] of p[0]) { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); }
  return [x0, y0, x1, y1];
}
export function unionBox(boxes: BBox[]): BBox {
  return boxes.reduce<BBox>((a, b) => [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3])], [Infinity, Infinity, -Infinity, -Infinity]);
}

function ringArea(r: Ring): number {
  let s = 0;
  for (let i = 0, j = r.length - 1; i < r.length; j = i++) s += (r[j][0] * r[i][1]) - (r[i][0] * r[j][1]);
  return s / 2;
}
/** The label point: area-weighted centroid of the largest polygon's outer ring (inside for convex shapes). */
export function labelPoint(polys: Poly[]): [number, number] {
  const big = polys.reduce((a, b) => (Math.abs(ringArea(b[0])) > Math.abs(ringArea(a[0])) ? b : a));
  const r = big[0];
  const a = ringArea(r);
  if (!a) return [r[0][0], r[0][1]];
  let cx = 0, cy = 0;
  for (let i = 0, j = r.length - 1; i < r.length; j = i++) {
    const f = r[j][0] * r[i][1] - r[i][0] * r[j][1];
    cx += (r[j][0] + r[i][0]) * f; cy += (r[j][1] + r[i][1]) * f;
  }
  const c: [number, number] = [cx / (6 * a), cy / (6 * a)];
  return pointIn(c, big) ? c : [(r[0][0] + r[Math.floor(r.length / 2)][0]) / 2, (r[0][1] + r[Math.floor(r.length / 2)][1]) / 2];
}
export function pointIn([x, y]: [number, number], poly: Poly): boolean {
  const inRing = (r: Ring) => {
    let c = false;
    for (let i = 0, j = r.length - 1; i < r.length; j = i++) {
      if ((r[i][1] > y) !== (r[j][1] > y) && x < ((r[j][0] - r[i][0]) * (y - r[i][1])) / (r[j][1] - r[i][1]) + r[i][0]) c = !c;
    }
    return c;
  };
  return inRing(poly[0]) && !poly.slice(1).some(inRing);
}

// ---------------------------------------------------------------------------------------------
// Encodings
// ---------------------------------------------------------------------------------------------
/** Tower height in metres: square-root scale (stated in the legend) so big areas don't flatten the rest. */
export function heightOf(v: number | null | undefined, max: number, top = 4200): number {
  if (v == null || !(v > 0) || !(max > 0)) return 0;
  return Math.max(60, Math.sqrt(v / max) * top);
}

/** The class (0..breaks.length) a value falls in; -1 for "no value". */
export function classOf(v: number | null | undefined, breaks: number[]): number {
  if (v == null || Number.isNaN(v)) return -1;
  let k = 0;
  while (k < breaks.length && v >= breaks[k]) k++;
  return k;
}

export type RGB = [number, number, number];
const hex = (h: string): RGB => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
/** Five stepped solid classes per scheme and theme (no gradients; spec §6.3). */
export const RAMPS: Record<'light' | 'dark', Record<'mama-seq' | 'mama-div', RGB[]>> = {
  light: {
    'mama-seq': ['#EFE8FF', '#D2C0FA', '#AF8FF2', '#8B5CE6', '#6D28D9'].map(hex),
    'mama-div': ['#1D4ED8', '#93AEEF', '#E6E1F5', '#F2A77E', '#C2410C'].map(hex),
  },
  dark: {
    'mama-seq': ['#2A2142', '#43307A', '#6847B5', '#8E6BE6', '#B9A2FF'].map(hex),
    'mama-div': ['#7DA2FF', '#3B5590', '#3A3449', '#9A5A35', '#FB923C'].map(hex),
  },
};
export const NO_VALUE: Record<'light' | 'dark', RGB> = { light: hex('#F1EEFA'), dark: hex('#221E2E') };

export function colourOf(v: number | null | undefined, breaks: number[], scheme: 'mama-seq' | 'mama-div', theme: 'light' | 'dark'): RGB {
  const k = classOf(v, breaks);
  if (k < 0) return NO_VALUE[theme];
  const ramp = RAMPS[theme][scheme];
  // fewer than 4 breaks: spread the classes across the ramp instead of using only the light end
  const idx = breaks.length >= 4 ? k : Math.round((k / Math.max(1, breaks.length)) * (ramp.length - 1));
  return ramp[Math.min(ramp.length - 1, idx)];
}

/** Quantile breaks (k classes) over the values present; same rule as market_map.py, used when a measure is swapped in the browser. */
export function breaksOf(values: (number | null | undefined)[], k = 5): number[] {
  const v = values.filter((x): x is number => x != null && !Number.isNaN(x)).sort((a, b) => a - b);
  if (v.length < k) return [...new Set(v)].slice(0, k - 1);
  const out: number[] = [];
  for (let j = 1; j < k; j++) {
    const x = v[Math.min(v.length - 1, Math.floor((v.length * j) / k))];
    const mag = x ? 10 ** Math.max(0, Math.floor(Math.log10(Math.abs(x))) - 1) : 1;
    out.push(Math.abs(x) >= 10 ? Math.round(x / mag) * mag : Math.round(x * 10) / 10);
  }
  return [...new Set(out)].sort((a, b) => a - b);
}

/** S$ amounts the way people say them: S$48.1M, S$950K. */
export function money(v: number): string {
  const a = Math.abs(v);
  return a >= 1e9 ? `S$${(v / 1e9).toFixed(1)}B` : a >= 1e6 ? `S$${(v / 1e6).toFixed(1)}M` : a >= 1e3 ? `S$${Math.round(v / 1e3)}K` : `S$${Math.round(v)}`;
}

export function fmt(key: Measure, v: number | null | undefined, opts: { approx?: boolean; unit?: boolean } = {}): string {
  if (v == null) return 'too few to tell';
  if (key === 'tam' || key === 'sam') return `${opts.approx ? '≈ ' : ''}${money(v)}`;
  const m = MEASURES[key];
  const n = m.pct ? `${v.toLocaleString('en-SG', { maximumFractionDigits: v < 1 && v > -1 ? 2 : 1 })}%`
    : Number.isInteger(v) ? v.toLocaleString('en-SG') : v.toLocaleString('en-SG', { maximumFractionDigits: 1 });
  const unit = opts.unit && !m.pct && m.unit !== 'companies' && m.unit !== 'accounts' ? ` ${m.unit}` : '';
  return `${opts.approx ? '≈ ' : ''}${n}${unit}`;
}

/** Legend text for one class: "< 120", "120–300", "≥ 900". */
export function classLabels(key: Measure, breaks: number[]): string[] {
  const f = (x: number) => fmt(key, x);
  if (!breaks.length) return ['all'];
  return [`< ${f(breaks[0])}`, ...breaks.slice(1).map((b, i) => `${f(breaks[i])} – ${f(b)}`), `≥ ${f(breaks[breaks.length - 1])}`];
}

/** Rank areas by a measure (largest first; no-value areas last, then by name). */
export function rankBy(areas: MapArea[], key: Measure): MapArea[] {
  return [...areas].sort((a, b) => {
    const x = a.values[key], y = b.values[key];
    if (x == null && y == null) return a.id.localeCompare(b.id);
    if (x == null) return 1;
    if (y == null) return -1;
    return y - x || a.id.localeCompare(b.id);
  });
}

// ---------------------------------------------------------------------------------------------
// Names (voice and search: "AMK", "toa payo", "jurong east")
// ---------------------------------------------------------------------------------------------
const ALIAS: Record<string, string> = { amk: 'ang-mo-kio', cbd: 'downtown-core', 'raffles-place': 'downtown-core', cck: 'choa-chu-kang',
  'toa-payo': 'toa-payoh', 'bukit-merah-view': 'bukit-merah', orchard_road: 'orchard', 'marina-bay': 'downtown-core' };
export const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');

/** An area id for a spoken or typed name; null when none or more than one could be meant. */
export function matchArea(query: string, areas: { id: string; name: string }[]): string | null {
  const q = ALIAS[slug(query)] ?? slug(query).replace(/-(area|town|estate)$/, '');
  if (!q) return null;
  const exact = areas.find(a => a.id === q || a.id.replace(/-/g, '') === q.replace(/-/g, ''));
  if (exact) return exact.id;
  const starts = areas.filter(a => a.id.startsWith(q));
  if (starts.length === 1) return starts[0].id;
  const within = areas.filter(a => a.id.includes(q));
  return within.length === 1 ? within[0].id : null;
}
