// Voice in the 3D space (3D Insights spec §7.1): what a spoken phrase does on the Insights map. Pure and
// tested. The grammar matches the whole utterance, as the chat grammar does, so "fly to Tampines tomorrow
// for a meeting" stays a question for Sales Mama. Spoken replies take their numbers from the bound scene.
import { fmt, matchArea, MEASURES, HEIGHT_MEASURES, type Measure } from './geo';

export type InsightAction =
  | { kind: 'island' }
  | { kind: 'fly'; ids: string[]; name: string; area: string | null }
  | { kind: 'ambiguous'; options: string[] }
  | { kind: 'zoom'; d: 1 | -1 }
  | { kind: 'rotate'; deg: number }
  | { kind: 'tilt'; deg: number }
  | { kind: 'view'; view: '3d' | 'top' | 'table' }
  | { kind: 'orbit'; on: boolean }
  | { kind: 'height'; key: Measure }
  | { kind: 'colour'; key: Measure }
  | { kind: 'pins'; on: boolean }
  | { kind: 'hexes'; on: boolean }
  | { kind: 'tour'; act: 'start' | 'next' | 'prev' | 'pause' | 'resume' | 'end' }
  | { kind: 'help' };

export interface PlaceList { areas: { id: string; name: string; region: string }[]; regions: { id: string; name: string }[] }

/** Local place names for speech-to-text vocabulary: the ones a generic model is most likely to mishear. */
export const PLACE_TERMS = ['Ang Mo Kio', 'Bedok', 'Bishan', 'Bukit Batok', 'Bukit Merah', 'Bukit Panjang', 'Bukit Timah', 'Choa Chu Kang',
  'Clementi', 'Geylang', 'Hougang', 'Jurong East', 'Jurong West', 'Kallang', 'Novena', 'Pasir Ris', 'Paya Lebar', 'Punggol', 'Queenstown',
  'Sembawang', 'Sengkang', 'Serangoon', 'Tampines', 'Tanglin', 'Toa Payoh', 'Woodlands', 'Yishun', 'whitespace', 'penetration', 'market tour'];

export const INSIGHTS_HELP = 'On the map, try: fly to Tampines, show the East, rotate left, top view, colour by growth, '
  + 'height by whitespace, show buildings, panorama, or start the market tour.';

const MEASURE_WORDS: [RegExp, Measure][] = [
  [/^(?:live )?(?:companies|company count|count|size|base|market base|number of companies)$/, 'base'],
  [/^addressable(?: companies| market)?$/, 'addressable'],
  [/^(?:density|companies per (?:square )?(?:kilometre|kilometer|km))$/, 'density'],
  [/^(?:growth|growing|new registrations|registrations)$/, 'growth'],
  [/^(?:age|median age)$/, 'age'],
  [/^(?:filing|filing on time|on time filing)$/, 'ontime'],
  [/^(?:white ?space|gaps?)$/, 'whitespace'],
  [/^penetration$/, 'penetration'],
  [/^coverage$/, 'coverage'],
  [/^(?:hubs|registration hubs)$/, 'hubs'],
  [/^(?:our |my )?accounts$/, 'accounts'],
];
const measureOf = (s: string): Measure | null => MEASURE_WORDS.find(([rx]) => rx.test(s.trim()))?.[1] ?? null;

const clean = (t: string) => t.toLowerCase().replace(/[’']/g, "'").replace(/[^a-z0-9' -]+/g, ' ').replace(/\s+/g, ' ').trim()
  .replace(/^(?:(?:hey )?mama|sales mama|ok|okay|please|can you|could you|now)\s+/, '').replace(/\s+(?:please|now)$/, '');

/** The place a phrase names: a region, an area, an ambiguous name, or null (not a place). */
function place(q: string, p: PlaceList): InsightAction | null {
  const s = q.replace(/^(?:the )/, '').replace(/\s+(?:region|area|town|estate|planning area)$/, '').trim();
  if (!s) return null;
  const r = p.regions.find(x => x.id === s.replace(/\s+/g, '-') || x.name.toLowerCase() === s);
  if (r) return { kind: 'fly', ids: p.areas.filter(a => a.region === r.id).map(a => a.id), name: `the ${r.name} region`, area: null };
  if (/^(?:singapore|the island|whole island|the whole island|everything)$/.test(s)) return { kind: 'island' };
  const id = matchArea(s, p.areas);
  if (id) return { kind: 'fly', ids: [id], name: p.areas.find(a => a.id === id)!.name, area: id };
  const first = s.split(' ')[0];
  const close = p.areas.filter(a => a.name.toLowerCase().startsWith(`${first} `) || a.name.toLowerCase() === first);
  if (close.length > 1 && s.split(' ').length === 1) return { kind: 'ambiguous', options: close.map(a => a.name) };
  return null;
}

export function parseInsight(text: string, places: PlaceList, ctx: { tour: boolean } = { tour: false }): InsightAction | null {
  const t = clean(text);
  if (!t) return null;
  if (/^what can i (?:say|do)(?: here)?$|^(?:map )?help$/.test(t)) return { kind: 'help' };

  // The tour
  if (/^(?:start|begin|play|run|give me|take me on|show me)(?: me)?(?: the| a)? (?:market )?tour$|^(?:market )?tour$/.test(t)) return { kind: 'tour', act: 'start' };
  if (/^(?:end|stop|finish|exit|close)(?: the)? (?:market )?tour$/.test(t)) return { kind: 'tour', act: 'end' };
  if (/^next stop$|^(?:go to the )?next one$/.test(t) || (ctx.tour && /^(?:next|go on|carry on|continue)$/.test(t))) return { kind: 'tour', act: 'next' };
  if (/^(?:previous|last) stop$/.test(t) || (ctx.tour && /^(?:back|previous|go back)$/.test(t))) return { kind: 'tour', act: 'prev' };
  if (ctx.tour && /^(?:pause|hold on|wait)(?: the tour)?$/.test(t)) return { kind: 'tour', act: 'pause' };
  if (ctx.tour && /^(?:resume|play|keep going)$/.test(t)) return { kind: 'tour', act: 'resume' };

  // Camera
  if (/^(?:show|take me to|go to|back to|zoom out to)(?: me)?(?: the)? (?:whole )?(?:island|singapore|map)$|^(?:(?:the )?whole island|reset(?: the)? (?:view|map|camera)|zoom all the way out)$/.test(t)) return { kind: 'island' };
  if (/^(?:zoom in|closer|get closer|move closer|go closer)$/.test(t)) return { kind: 'zoom', d: 1 };
  if (/^(?:zoom out|further(?: out)?|pull back|move back)$/.test(t)) return { kind: 'zoom', d: -1 };
  const rot = /^(?:rotate|turn|spin)(?: it| the map| the view)?(?: (left|right))?$/.exec(t);
  if (rot) return { kind: 'rotate', deg: rot[1] === 'left' ? -45 : 45 };
  if (/^turn (?:it )?around$/.test(t)) return { kind: 'rotate', deg: 180 };
  const tilt = /^tilt(?: it| the map| the view)? (up|down)$/.exec(t);
  if (tilt) return { kind: 'tilt', deg: tilt[1] === 'up' ? 10 : -10 };
  if (/^(?:top view|top down|bird's eye(?: view)?|view from above|look from above|flat map|show it flat)$/.test(t)) return { kind: 'view', view: 'top' };
  if (/^(?:3d|three d)(?: view)?$|^back to (?:3d|three d|the map)$|^show (?:the )?(?:3d|three d)(?: view)?$/.test(t)) return { kind: 'view', view: '3d' };
  if (/^(?:show(?: me)? the table|table(?: view)?|show the numbers)$/.test(t)) return { kind: 'view', view: 'table' };
  if (/^(?:panorama|start(?: the)? panorama|fly around|orbit|spin around|go round)$/.test(t)) return { kind: 'orbit', on: true };
  if (/^(?:stop(?: the)? (?:panorama|spinning|rotating|orbit)|hold still|freeze)$/.test(t)) return { kind: 'orbit', on: false };

  // Measures and layers
  const h = /^(?:make )?(?:the )?(?:height|towers?|bars?)(?: show| by| for| as| is)+ (.+)$/.exec(t);
  if (h) { const k = measureOf(h[1]); if (k && HEIGHT_MEASURES.includes(k)) return { kind: 'height', key: k }; return null; }
  const c = /^(?:colou?r|shade)(?: it| the map| the towers)?(?: by| for| as| with)+ (.+)$/.exec(t);
  if (c) { const k = measureOf(c[1]); return k ? { kind: 'colour', key: k } : null; }
  const hx = /^(show|hide)(?: me)?(?: the)? (?:hexagons?|hexes|buildings|building level|street level)$/.exec(t);
  if (hx) return { kind: 'hexes', on: hx[1] === 'show' };
  if (/^(?:building level|zoom to (?:building|street) level)$/.test(t)) return { kind: 'hexes', on: true };
  const pins = /^(show|hide)(?: me)? (?:my |our |the )?accounts$/.exec(t);
  if (pins) return { kind: 'pins', on: pins[1] === 'show' };

  // Places: "fly to Tampines", "show me the East", "go to Jurong East"
  const fly = /^(?:fly|go|take me|zoom|move|jump|head)(?: me)?(?: (?:to|into|in on|over to|over))+ (.+)$/.exec(t)
    ?? /^(?:show|show me|open|focus on|where is)(?: me)? (.+)$/.exec(t);
  if (fly) return place(fly[1], places);
  return null;
}

/** What Mama says after doing it. Numbers come from the scene on screen (the bound map3d data). */
export function insightReply(a: InsightAction, scene: { noun: string; height: Measure; value: (id: string) => { v: number | null; approx: boolean } | null }): string {
  switch (a.kind) {
    case 'island': return 'Here is Singapore.';
    case 'fly': {
      if (!a.area) return `Here is ${a.name}.`;
      const x = scene.value(a.area);
      if (!x || x.v == null) return `Here is ${a.name}.`;
      const n = fmt(scene.height, x.v);
      const what = scene.height === 'base' ? scene.noun : MEASURES[scene.height].label.toLowerCase();
      return scene.height === 'base' || scene.height === 'addressable' || scene.height === 'whitespace'
        ? `Here is ${a.name}: ${x.approx ? 'about ' : ''}${n} ${scene.height === 'base' ? what : `${what}`}.`
        : `Here is ${a.name}: ${what} ${n}.`;
    }
    case 'ambiguous': return `Did you mean ${a.options.slice(0, -1).join(', ')} or ${a.options[a.options.length - 1]}?`;
    case 'zoom': return a.d > 0 ? 'Closer.' : 'Further out.';
    case 'rotate': return a.deg === 180 ? 'Turning around.' : 'Turning.';
    case 'tilt': return a.deg > 0 ? 'Tilting up.' : 'Tilting down.';
    case 'view': return a.view === 'top' ? 'Top view.' : a.view === 'table' ? 'Here is the table.' : 'Back to 3D.';
    case 'orbit': return a.on ? 'Flying around.' : 'Holding still.';
    case 'height': return `Height now shows ${MEASURES[a.key].label.toLowerCase()}.`;
    case 'colour': return `Colour now shows ${MEASURES[a.key].label.toLowerCase()}.`;
    case 'pins': return a.on ? 'Your accounts are in violet.' : 'Accounts hidden.';
    case 'hexes': return a.on ? 'Here it is building by building: each hexagon is about 300 metres.' : 'Back to the planning areas.';
    case 'tour': return { start: '', next: '', prev: '', pause: 'Paused.', resume: 'Carrying on.', end: 'Tour ended.' }[a.act];
    case 'help': return INSIGHTS_HELP;
  }
}
