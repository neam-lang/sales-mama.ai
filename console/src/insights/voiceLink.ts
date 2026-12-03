// The bridge between the voice controller and the Insights map (3D Insights spec §7). The map registers a
// handler while it is on screen; the controller tries it first, so map phrases never reach the model.
// The controller registers a speaker, so the map can narrate the tour in Sales Mama's voice.

export interface InsightsSpeaker {
  say: (text: string, id: string) => void;
  stop: () => void;
  speaking: () => boolean;
  /** True when spoken answers are on or a live conversation is running: narrate only then. */
  enabled: () => boolean;
}

/** What the map did with a phrase. pending: a market question answered by the fast lane; it resolves to the
 *  sentence to speak, or to fallback when the map could not answer (then it is a question for Sales Mama). */
export type MapAnswer = { say: string } | { fallback: true };
export type InsightsResult = { reply: string; pending?: Promise<MapAnswer> };
type Handler = (text: string) => InsightsResult | null;
let handler: Handler | null = null;
let speaker: InsightsSpeaker | null = null;

export function setInsightsHandler(h: Handler | null) { handler = h; }
/** The map's answer to a spoken phrase, or null to treat it as a question. */
export function tryInsights(text: string): InsightsResult | null { return handler ? handler(text) : null; }

// The live greeting waits for the realistic face (so the first words come with lips), at most GREET_WAIT_MS.
export const GREET_WAIT_MS = 9000;
let faceGreets = false;
let greeter: { say: () => void; timer: ReturnType<typeof setTimeout> } | null = null;
/** The face is on the map and can be joined: it will greet when it is on screen. */
export function setFaceGreets(on: boolean) { faceGreets = on; if (!on) greetNow(); }
export function faceWillGreet() { return faceGreets; }
/** Hold a greeting for the face; it is said by greetNow() or, failing that, after GREET_WAIT_MS. */
export function holdGreeting(say: () => void) {
  if (greeter) clearTimeout(greeter.timer);
  greeter = { say, timer: setTimeout(greetNow, GREET_WAIT_MS) };
}
/** Say the held greeting now (the face is on screen, or it could not join). */
export function greetNow() { const g = greeter; greeter = null; if (g) { clearTimeout(g.timer); g.say(); } }
/** Drop a held greeting (the conversation ended first). */
export function dropGreeting() { if (greeter) clearTimeout(greeter.timer); greeter = null; }

let asked: (() => void) | null = null;
/** The map is told when a question was sent from it, so it opens the scene that comes back. */
export function setInsightsAskListener(f: (() => void) | null) { asked = f; }
export function notifyInsightsAsked() { asked?.(); }

export function setInsightsSpeaker(s: InsightsSpeaker | null) { speaker = s; }
export function insightsSpeaker(): InsightsSpeaker | null { return speaker; }
