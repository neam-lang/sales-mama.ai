// From the map to leads (3D Insights): the voice phrases, the server allow-list, the CSV and the save prompt.
import { describe, expect, it } from 'vitest';
import { parseMarketQuestion } from '../shared/insightsVoice';
import { marketArgs } from '../server/market';
import { leadsCsv, saveLeadsPrompt, LENSES } from '../src/insights/InsightsView';
import type { LeadsResult } from '../shared/geo';

const places = {
  areas: [{ id: 'geylang', name: 'Geylang' }, { id: 'jurong-east', name: 'Jurong East' }, { id: 'downtown-core', name: 'Downtown Core' }],
  regions: [{ id: 'east', name: 'East' }],
} as any;

describe('leads by voice', () => {
  it.each([
    ['find leads in Geylang', 'geylang'],
    ['who should we call in Jurong East', 'jurong-east'],
    ['show me the prospects in Downtown Core', 'downtown-core'],
    ['give me a shortlist for the East', 'east'],
  ])('%s', (q, area) => {
    const m = parseMarketQuestion(q, places, 'fnb');
    expect(m?.cmd).toBe('leads');
    expect(m?.area).toBe(area);
    expect(m?.segment).toBe('fnb');
  });
  it('no place: the view fills in the selected area', () => {
    const m = parseMarketQuestion('narrow it down to leads', places, 'clinics');
    expect(m).toMatchObject({ cmd: 'leads', area: '' });
  });
  it('a flight is still a flight', () => {
    expect(parseMarketQuestion('compare Geylang and Jurong East', places)?.cmd).toBe('compare');
  });
});

describe('leads on the server', () => {
  it('is read-only: never --save, top clamped to 50', () => {
    const a = marketArgs({ cmd: 'leads', area: 'geylang', segment: 'fnb', top: 500 } as any);
    expect(a).toEqual(['leads', '--segment', 'fnb', '--area', 'geylang', '--top', '50']);
    expect((a as string[]).includes('--save')).toBe(false);
  });
  it('refuses a missing or odd area', () => {
    expect(marketArgs({ cmd: 'leads' } as any)).toEqual({ error: 'area?' });
    expect(marketArgs({ cmd: 'leads', area: 'geylang; rm -rf /' } as any)).toEqual({ error: 'area?' });
  });
});

const L: LeadsResult = {
  area: 'Geylang', area_ids: ['geylang'], segment: 'fnb', noun: 'F&B companies', score_rule: 'fit', funnel: [],
  rows: [{ rank: 1, uen: '201401234K', name: 'KOPI, "BEST" PTE. LTD.', ssic: '56111', ssic_desc: 'Restaurants', registered: '2014-01-01',
    annual_return: '2026-06-01', officers: 4, postal: '389000', area: 'geylang', area_name: 'Geylang', score: 72, signals: ['12 yrs', 'own unit'], approx: false }],
};

describe('saving a shortlist', () => {
  it('the CSV has the /company-check leads columns, quoted safely', () => {
    const csv = leadsCsv(L).split('\n');
    expect(csv[0]).toBe('name,reg_id,reg_type,market,industry,city,employees,domain,ssic,ssic_desc,registered,annual_return,officers,rank,why,source');
    expect(csv[1]).toContain('"KOPI, ""BEST"" PTE. LTD.",201401234K,uen,SG,fnb');
    expect(csv[1]).toContain('map-leads');
  });
  it('saving is a prompt to Sales Mama that runs the script with --save', () => {
    const p = saveLeadsPrompt({ ...L, area: 'East region' }, 25);
    expect(p).toContain('python3 scripts/market_map.py leads --area "East" --segment fnb --top 25 --save');
    expect(p).toContain('/mama-ingest');
  });
});

describe('lenses', () => {
  it('four lenses, each with a plain-words hint', () => {
    expect(LENSES.map(l => l.id)).toEqual(['size', 'heat', 'opportunity', 'momentum']);
    expect(LENSES.every(l => l.hint.length > 10)).toBe(true);
  });
});
