// 3D Insights helpers (shared/geo.ts) and the real knowledge/geo outlines.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { bboxOf, breaksOf, classLabels, classOf, colourOf, fmt, heightOf, labelPoint, matchArea, pointIn, polysOf, rankBy, RAMPS, sceneOf,
  type GeoCollection, type MapArea } from '../shared/geo';
import { parseCommand } from '../shared/voice';
import { buildPrompt } from '../src/insights/InsightsView';

const geo = JSON.parse(readFileSync(join(__dirname, '..', '..', 'knowledge', 'geo', 'sg_planning_areas.geojson'), 'utf8')) as GeoCollection;
const names = geo.features.map(f => f.properties);

describe('knowledge/geo outlines', () => {
  it('has the 55 URA planning areas in 5 regions', () => {
    expect(geo.features).toHaveLength(55);
    expect(new Set(names.map(n => n.region))).toEqual(new Set(['central', 'east', 'north', 'north-east', 'west']));
  });
  it('puts every label point inside its own area', () => {
    for (const f of geo.features) {
      const polys = polysOf(f);
      const p = labelPoint(polys);
      expect(polys.some(poly => pointIn(p, poly)), f.properties.id).toBe(true);
    }
  });
  it('keeps Singapore where it is', () => {
    const [x0, y0, x1, y1] = bboxOf(geo.features.flatMap(polysOf));
    expect(x0).toBeGreaterThan(103.5); expect(x1).toBeLessThan(104.2); expect(y0).toBeGreaterThan(1.1); expect(y1).toBeLessThan(1.5);
  });
});

describe('encodings', () => {
  it('heights use a square-root scale, with a visible floor', () => {
    expect(heightOf(100, 100, 4000)).toBe(4000);
    expect(heightOf(25, 100, 4000)).toBe(2000);
    expect(heightOf(0, 100)).toBe(0);
    expect(heightOf(null, 100)).toBe(0);
    expect(heightOf(0.0001, 100)).toBe(60);
  });
  it('classes and labels agree', () => {
    const b = [10, 20, 30, 40];
    expect([5, 10, 25, 40, 99].map(v => classOf(v, b))).toEqual([0, 1, 2, 4, 4]);
    expect(classOf(null, b)).toBe(-1);
    expect(classLabels('base', b)).toEqual(['< 10', '10 – 20', '20 – 30', '30 – 40', '≥ 40']);
    expect(classLabels('growth', [-5, 0, 5, 10])[0]).toBe('< -5%');
  });
  it('uses stepped solid colours, never a blend', () => {
    const all = [...RAMPS.light['mama-seq'], ...RAMPS.light['mama-div']].map(c => c.join());
    for (const v of [-100, 0, 3, 7, 50]) expect(all).toContain(colourOf(v, [-5, 0, 5, 10], 'mama-div', 'light').join());
    expect(colourOf(null, [1, 2, 3, 4], 'mama-seq', 'dark')).not.toEqual(RAMPS.dark['mama-seq'][0]);
  });
  it('quantile breaks match market_map.py rounding', () => {
    expect(breaksOf([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])).toEqual([3, 5, 7, 9]);
    expect(breaksOf([120, 340, 560, 780, 1000, 1220, 1440, 1660, 1880, 2100])).toEqual([560, 1000, 1400, 1900]);
    expect(breaksOf([null, 1, 2])).toEqual([1, 2]);
  });
  it('formats numbers honestly', () => {
    expect(fmt('base', 9618)).toBe('9,618');
    expect(fmt('growth', -3.3)).toBe('-3.3%');
    expect(fmt('penetration', 0.42)).toBe('0.42%');
    expect(fmt('base', 412, { approx: true })).toBe('≈ 412');
    expect(fmt('age', 8.4, { unit: true })).toBe('8.4 yrs');
    expect(fmt('growth', null)).toBe('too few to tell');
  });
  it('ranks with no-value areas last', () => {
    const a = (id: string, v: number | null) => ({ id, name: id, region: 'east', area_km2: 1, approx: false, values: { growth: v } }) as MapArea;
    expect(rankBy([a('x', null), a('b', 2), a('a', 2), a('c', 5)], 'growth').map(r => r.id)).toEqual(['c', 'a', 'b', 'x']);
  });
});

describe('names', () => {
  it('matches spoken and typed area names', () => {
    expect(matchArea('Tampines', names)).toBe('tampines');
    expect(matchArea('jurong east', names)).toBe('jurong-east');
    expect(matchArea('AMK', names)).toBe('ang-mo-kio');
    expect(matchArea('choa chu kang', names)).toBe('choa-chu-kang');
    expect(matchArea('toa payo', names)).toBe('toa-payoh');
    expect(matchArea('bukit', names)).toBeNull();          // Batok, Merah, Panjang or Timah: ask, never guess
    expect(matchArea('jurong', names)).toBeNull();
    expect(matchArea('', names)).toBeNull();
  });
});

describe('scenes and prompts', () => {
  it('finds the map3d section in a market_map.py file', () => {
    expect(sceneOf({ title: 't', summary: [], order: ['map'], sections: { map: { kind: 'map3d', areas: [] } } })?.kind).toBe('map3d');
    expect(sceneOf({ title: 't', summary: [], order: [], sections: { x: { kind: 'metrics' } } })).toBeNull();
    expect(sceneOf(null)).toBeNull();
  });
  it('asks Sales Mama to run the script, never computes in the browser', () => {
    const p = buildPrompt({ id: 'professional_services', label: 'Professional services', flag: '--segment professional_services' });
    expect(p).toContain('python3 scripts/market_map.py overview --segment professional_services --out company-check/reports/map-professional-services.json');
    expect(buildPrompt({ id: 'all', label: 'All live companies', flag: '' })).toContain('market_map.py overview --out company-check/reports/map-all.json');
  });
  it('opens Insights by voice', () => {
    for (const s of ['open the market map', 'show me insights', 'open the 3d map', 'go to the 3d insights'])
      expect(parseCommand(s), s).toEqual({ kind: 'go', route: 'insights' });
    expect(parseCommand('what is the market size for clinics')).toBeNull();
  });
});

describe('Map3D surfaces', () => {
  it('the mama-market worked example validates cleanly', async () => {
    const { splitParts } = await import('../shared/a2ui');
    const text = '```a2ui\n' + readFileSync(join(__dirname, 'fixtures', 'a2ui', 'market-clinics.json'), 'utf8') + '\n```';
    const parts = splitParts(text);
    expect(parts.map(p => p.kind)).toEqual(['surface']);
    expect((parts[0] as any).issues).toEqual([]);
  });
  it('flags a Map3D with a typed-in scene', async () => {
    const { splitParts } = await import('../shared/a2ui');
    const bad = { surfaceId: 'm', dataRef: 'company-check/reports/map-x.json', components: [{ id: 'root', component: 'Map3D', scene: { kind: 'map3d', areas: [] } }] };
    const parts = splitParts('```a2ui\n' + JSON.stringify(bad) + '\n```');
    expect(JSON.stringify((parts[0] as any).issues ?? [])).toMatch(/scene|bind|path/i);
  });
});

describe('Market Tour', () => {
  it('gives each stop time to read, and five stops take about 45 seconds', async () => {
    const { dwellFor } = await import('../src/insights/tour');
    const stop = (words: number) => ({ title: 't', text: Array(words).fill('w').join(' '), camera: 'island' as const, focus: [], height: 'base' as const, colour: 'growth' as const, halos: [] });
    expect(dwellFor(stop(3), false)).toBe(7);
    expect(dwellFor(stop(60), false)).toBe(12);
    const total = [12, 16, 15, 12, 17].reduce((a, w) => a + dwellFor(stop(w), false), 0);
    expect(total).toBeGreaterThanOrEqual(35); expect(total).toBeLessThanOrEqual(55);
  });
  it('asks Sales Mama for a tour with the right segment and file', async () => {
    const { tourPrompt } = await import('../src/insights/InsightsView');
    expect(tourPrompt('clinics', 'clinic companies')).toContain('market_map.py tour --segment clinics --out company-check/reports/map-clinics-tour.json');
    expect(tourPrompt('all', 'live companies')).toContain('market_map.py tour --out company-check/reports/map-all-tour.json');
  });
});

describe('Share page', () => {
  it('is self-contained: no scripts, no network, all 55 areas and how it was computed', async () => {
    const { sharePage } = await import('../shared/insightsShare');
    const areas = names.map((n, i) => ({ id: n.id, name: n.name, region: n.region, area_km2: n.area_km2, approx: i % 3 === 0, values: { base: 100 + i, growth: i - 20 } }));
    const html = sharePage({ title: 'Singapore market: clinic companies <b>', summary: ['Lead.', 'More.'], asOf: '2026-10-14', licence: 'Contains information from … (https://data.gov.sg/open-data-licence).',
      height: 'base', colour: 'growth', png: 'data:image/png;base64,AAAA', svg: '<svg><path d="M0,0Z" onclick="x()"/><script>alert(1)</script></svg>',
      areas, method: { note: 'Registered address.', definitions: { base: 'Live companies.' }, placement: { exact: 5, sector: 4 } },
      legend: [{ label: '< 0%', swatch: 'rgb(1,2,3)' }], generated: '2026-11-29T00:00:00Z' });
    expect(html).not.toMatch(/<script|onclick|<link|src="http|url\(http/i);
    expect(html).toContain('&lt;b&gt;');                                   // titles are escaped
    expect((html.match(/<tr><th scope="row">/g) ?? []).length).toBe(55);
    expect(html).toContain('≈ 154');                                       // estimated counts keep their mark
    expect(html).toContain('How this was computed');
    expect(html).toContain('data:image/png;base64,AAAA');
  });
  it('drops an image that is not a PNG data URL', async () => {
    const { sharePage } = await import('../shared/insightsShare');
    const html = sharePage({ title: 't', summary: [], height: 'base', colour: 'growth', png: 'https://evil.example/x.png', svg: '<svg/>', areas: [],
      method: { note: '', definitions: {}, placement: {} }, legend: [], generated: '2026-11-29' });
    expect(html).not.toContain('evil.example');
  });
});
