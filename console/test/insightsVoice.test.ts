// Voice on the 3D map (3D Insights spec §7.1): every phrase in the table, and near-misses that must stay questions.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { insightReply, parseInsight, PLACE_TERMS, type PlaceList } from '../shared/insightsVoice';
import { vocabulary } from '../shared/mentions';

const geo = JSON.parse(readFileSync(join(__dirname, '..', '..', 'knowledge', 'geo', 'sg_planning_areas.geojson'), 'utf8'));
const places: PlaceList = {
  areas: geo.features.map((f: any) => ({ id: f.properties.id, name: f.properties.name, region: f.properties.region })),
  regions: [{ id: 'central', name: 'Central' }, { id: 'east', name: 'East' }, { id: 'north', name: 'North' }, { id: 'north-east', name: 'North-East' }, { id: 'west', name: 'West' }],
};
const p = (t: string, tour = false) => parseInsight(t, places, { tour });

describe('map phrases', () => {
  it.each([
    ['Show me Singapore', { kind: 'island' }], ['the whole island', { kind: 'island' }], ['reset the view', { kind: 'island' }],
    ['zoom in', { kind: 'zoom', d: 1 }], ['closer', { kind: 'zoom', d: 1 }], ['zoom out', { kind: 'zoom', d: -1 }],
    ['rotate left', { kind: 'rotate', deg: -45 }], ['Mama, rotate right.', { kind: 'rotate', deg: 45 }], ['turn around', { kind: 'rotate', deg: 180 }],
    ['tilt up', { kind: 'tilt', deg: 10 }], ['tilt the map down', { kind: 'tilt', deg: -10 }],
    ['top view', { kind: 'view', view: 'top' }], ["bird's eye view", { kind: 'view', view: 'top' }], ['back to 3D', { kind: 'view', view: '3d' }],
    ['show the table', { kind: 'view', view: 'table' }], ['panorama', { kind: 'orbit', on: true }], ['fly around', { kind: 'orbit', on: true }],
    ['stop spinning', { kind: 'orbit', on: false }], ['height by growth', null], ['height by whitespace', { kind: 'height', key: 'whitespace' }],
    ['colour by growth', { kind: 'colour', key: 'growth' }], ['color it by penetration', { kind: 'colour', key: 'penetration' }],
    ['make the towers show addressable companies', { kind: 'height', key: 'addressable' }],
    ['show our accounts', { kind: 'pins', on: true }], ['hide my accounts', { kind: 'pins', on: false }],
    ['start the tour', { kind: 'tour', act: 'start' }], ['give me the market tour', { kind: 'tour', act: 'start' }],
    ['next stop', { kind: 'tour', act: 'next' }], ['previous stop', { kind: 'tour', act: 'prev' }], ['end tour', { kind: 'tour', act: 'end' }],
    ['what can I say here?', { kind: 'help' }],
  ])('%s', (text, want) => { expect(p(text)).toEqual(want); });

  it('flies to areas and regions by spoken name', () => {
    expect(p('fly to Tampines')).toEqual({ kind: 'fly', ids: ['tampines'], name: 'Tampines', area: 'tampines' });
    expect(p('go to Jurong East')).toMatchObject({ area: 'jurong-east' });
    expect(p('take me to choa chu kang')).toMatchObject({ area: 'choa-chu-kang' });
    expect(p('zoom into AMK')).toMatchObject({ area: 'ang-mo-kio' });
    expect(p('show me the East')).toMatchObject({ kind: 'fly', name: 'the East region', area: null });
    expect((p('show me the east region') as any).ids).toHaveLength(6);
    expect(p('fly to the north-east')).toMatchObject({ name: 'the North-East region' });
  });
  it('asks instead of guessing between similar names', () => {
    expect(p('fly to Bukit')).toEqual({ kind: 'ambiguous', options: ['Bukit Batok', 'Bukit Merah', 'Bukit Panjang', 'Bukit Timah'] });
    expect(p('go to Jurong')).toEqual({ kind: 'ambiguous', options: ['Jurong East', 'Jurong West'] });
  });
  it('tour words like "next" act only while a tour is running', () => {
    expect(p('next')).toBeNull();
    expect(p('next', true)).toEqual({ kind: 'tour', act: 'next' });
    expect(p('pause', true)).toEqual({ kind: 'tour', act: 'pause' });
    expect(p('pause')).toBeNull();
  });
  it.each([
    'fly to Tampines tomorrow for a meeting', 'how big is the clinic market', 'compare Tampines and Jurong East',
    'what is the market size for IT Care', 'show me the calendar', 'open the calendar', 'tell me about Tampines',
    'stop', 'show me clinics in Singapore', 'where should Mike focus',
  ])('"%s" stays a question or a chat command', text => { expect(p(text)).toBeNull(); });
});

describe('spoken replies', () => {
  const scene = { noun: 'clinic companies', height: 'base' as const, value: (id: string) => (id === 'tampines' ? { v: 224, approx: true } : null) };
  it('take their numbers from the scene', () => {
    expect(insightReply({ kind: 'fly', ids: ['tampines'], name: 'Tampines', area: 'tampines' }, scene)).toBe('Here is Tampines: about 224 clinic companies.');
    expect(insightReply({ kind: 'fly', ids: ['a', 'b'], name: 'the East region', area: null }, scene)).toBe('Here is the East region.');
    expect(insightReply({ kind: 'ambiguous', options: ['Jurong East', 'Jurong West'] }, scene)).toBe('Did you mean Jurong East or Jurong West?');
    expect(insightReply({ kind: 'colour', key: 'growth' }, scene)).toBe('Colour now shows new registrations vs prior year.');
  });
  it('local place names go to speech-to-text first, within its 100-term limit', () => {
    const v = vocabulary(Array.from({ length: 120 }, (_, i) => ({ id: `acc-${i}`, name: `Account ${i}` })) as any, PLACE_TERMS);
    expect(v).toContain('Choa Chu Kang');
    expect(v).toContain('Toa Payoh');
    expect(v.length).toBeLessThanOrEqual(100);
  });
});

describe('building level', () => {
  it('shows and hides the hexagons by voice', () => {
    expect(p('show buildings')).toEqual({ kind: 'hexes', on: true });
    expect(p('show the hexagons')).toEqual({ kind: 'hexes', on: true });
    expect(p('building level')).toEqual({ kind: 'hexes', on: true });
    expect(p('hide hexagons')).toEqual({ kind: 'hexes', on: false });
  });
});

describe('market questions the map answers itself', async () => {
  const { parseMarketQuestion } = await import('../shared/insightsVoice');
  const q = (t: string, seg = 'clinics') => parseMarketQuestion(t, places, seg);
  it.each([
    ['How big is the clinic market?', { cmd: 'overview', segment: 'clinics' }],
    ['Where is the whitespace for F&B companies on the map?', { cmd: 'rank', segment: 'fnb', by: 'whitespace' }],
    ['Which areas are growing fastest?', { cmd: 'rank', segment: 'clinics', by: 'growth' }],
    ['Which planning areas have the most clinic companies?', { cmd: 'rank', by: 'base' }],
    ['Compare the East and the West', { cmd: 'compare', areas: 'east,west' }],
    ['Mama, compare Tampines with Jurong East for retail', { cmd: 'compare', segment: 'retail', areas: 'tampines,jurong-east' }],
    ['Size the IT Care market for clinics in Bedok', { cmd: 'size', product: 'it-care', area: 'bedok' }],
    ['What is the market size for cloud phone?', { cmd: 'size', product: 'cloud-phone' }],
    ['Any hot spots for F&B?', { cmd: 'stats', test: 'hotspots', segment: 'fnb' }],
    ['F&B in Bukit Merah', { cmd: 'area', segment: 'fnb', area: 'bukit-merah' }],
    ['Tell me about Tampines', { cmd: 'area', area: 'tampines' }],
    ['Is the market concentrated?', { cmd: 'stats', test: 'concentration' }],
  ])('%s', (text, want) => { expect(q(text)).toMatchObject(want); });
  it.each(['Hey.', 'What is the best thing to do in the world?', 'Draft a first email to Tidewater Supplies', 'Brief me on Kestrel Physio'])(
    '"%s" is not a market question', text => { expect(q(text)).toBeNull(); });
});
