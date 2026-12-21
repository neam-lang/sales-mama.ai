// Sales Mama outbound call flow, step 2 (ADR-0011): turn the key press or speech into an outcome, say the
// matching approved line, record only the outcome (never the speech text) in the Sync map, hang up.
// No input on the first try: say "sorry, we did not catch that" and ask once more; then `no_response`.
const fs = require('fs');

function flow() {
  return JSON.parse(fs.readFileSync(Runtime.getAssets()['/flow.json'].path, 'utf8'));
}

async function record(context, callSid, data) {
  const map = context.getTwilioClient().sync.v1
    .services(context.SYNC_SERVICE_SID).syncMaps(context.SYNC_MAP_SID);
  const item = Object.assign({ ts: new Date().toISOString() }, data);
  try {
    await map.syncMapItems.create({ key: callSid, data: item });
  } catch (e) {
    await map.syncMapItems(callSid).update({ data: item });
  }
}

function classify(f, digits, speech) {
  if (digits && f.digits[digits]) return [f.digits[digits], 'dtmf'];
  const said = (speech || '').toLowerCase();
  if (!said) return ['', ''];
  for (const [outcome, words] of f.keywords) {  // ordered: stop first, "not interested" before "interested"
    if (words.some((w) => said.includes(w))) return [outcome, 'speech'];
  }
  return ['', ''];
}

exports.handler = async function (context, event, callback) {
  const twiml = new Twilio.twiml.VoiceResponse();
  const f = flow();
  const id = event.script || '';
  const s = f.scripts[id];
  if (!s) {
    twiml.hangup();
    return callback(null, twiml);
  }
  const tries = parseInt(event.try || '1', 10);
  const [outcome, via] = classify(f, (event.Digits || '').trim(), event.SpeechResult);
  if (!outcome && tries < 2) {
    twiml.play(s.audio.no_input);
    const g = twiml.gather({
      input: 'dtmf speech', numDigits: 1, timeout: f.gather.timeout, speechTimeout: f.gather.speech_timeout,
      language: f.gather.language, speechModel: f.gather.model, hints: f.hints,
      actionOnEmptyResult: true,
      action: `/gather?script=${encodeURIComponent(id)}&try=2&by=${encodeURIComponent(event.by || '')}`,
    });
    g.play(s.audio.menu);
    return callback(null, twiml);
  }
  const final = outcome || 'no_response';
  twiml.play(s.audio[final] || s.audio.goodbye);
  await record(context, event.CallSid, { outcome: final, via, answered_by: event.by || '', script: id });
  twiml.hangup();
  return callback(null, twiml);
};
