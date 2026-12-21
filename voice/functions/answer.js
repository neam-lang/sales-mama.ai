// Sales Mama outbound call flow, step 1 (ADR-0011). Deployed by `python3 scripts/call.py deploy` as a
// protected Twilio Function: only Twilio-signed requests reach it.
// Twilio calls this when the call connects, with AnsweredBy from answering-machine detection.
// Machine, fax or IVR: record `machine` and hang up, no message. Otherwise: greeting, then the menu with a
// Gather for one key press or speech. Nothing is recorded or transcribed; only the outcome is kept.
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

exports.handler = async function (context, event, callback) {
  const twiml = new Twilio.twiml.VoiceResponse();
  const f = flow();
  const id = event.script || '';
  const s = f.scripts[id];
  if (!s) {
    twiml.hangup();
    return callback(null, twiml);
  }
  const by = event.AnsweredBy || 'unknown';
  if (/^machine|^fax/.test(by)) {
    await record(context, event.CallSid, { outcome: 'machine', answered_by: by, script: id });
    twiml.hangup();
    return callback(null, twiml);
  }
  twiml.play(s.audio.greeting);
  const g = twiml.gather({
    input: 'dtmf speech', numDigits: 1, timeout: f.gather.timeout, speechTimeout: f.gather.speech_timeout,
    language: f.gather.language, speechModel: f.gather.model, hints: f.hints,
    actionOnEmptyResult: true,
    action: `/gather?script=${encodeURIComponent(id)}&try=1&by=${encodeURIComponent(by)}`,
  });
  g.play(s.audio.menu);
  return callback(null, twiml);
};
