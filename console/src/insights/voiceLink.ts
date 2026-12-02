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

type Handler = (text: string) => { reply: string } | null;
let handler: Handler | null = null;
let speaker: InsightsSpeaker | null = null;

export function setInsightsHandler(h: Handler | null) { handler = h; }
/** The map's answer to a spoken phrase, or null to treat it as a question. */
export function tryInsights(text: string): { reply: string } | null { return handler ? handler(text) : null; }

let asked: (() => void) | null = null;
/** The map is told when a question was sent from it, so it opens the scene that comes back. */
export function setInsightsAskListener(f: (() => void) | null) { asked = f; }
export function notifyInsightsAsked() { asked?.(); }

export function setInsightsSpeaker(s: InsightsSpeaker | null) { speaker = s; }
export function insightsSpeaker(): InsightsSpeaker | null { return speaker; }
