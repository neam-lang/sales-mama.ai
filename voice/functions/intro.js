// Sales Mama "intro" call flow (ADR-0011): listen first, greet, ask the name, thank by name, hang up.
// Deployed by `python3 scripts/call.py test-call --flow intro` (protected: only Twilio-signed requests).
//   step=listen  wait up to LISTEN_SECONDS for the person to speak ("hello"), then greet either way
//   step=greet   "Hi, I am Praveen. How are you?" and listen to the reply (not kept)
//   step=ask     "Good to hear. May I know your name, please?" and listen
//   step=name    take the name from what was said (pleasantries like "fine, thank you" removed); ask once
//                more if nothing is left; thank by name via /say
// Only the outcome and the name are kept (Sync map), never the recording or the rest of the speech.
const NAME_RE = /(?:my name is|name's|this is|i am|i'm|it's|its|call me)\s+([a-z][a-z.' -]{0,40})/i;

async function record(context, callSid, data) {
  const map = context.getTwilioClient().sync.v1
    .services(context.SYNC_SERVICE_SID).syncMaps(context.SYNC_MAP_SID);
  const item = Object.assign({ ts: new Date().toISOString(), flow: 'intro' }, data);
  try {
    await map.syncMapItems.create({ key: callSid, data: item });
  } catch (e) {
    await map.syncMapItems(callSid).update({ data: item });
  }
}

const FILLER = /\b(hi|hello|hey|yes|yeah|sure|ok|okay|fine|good|great|well|i'm|im|am|doing|thank you|thanks|and you|how are you|sir|madam|please|um|uh)\b/gi;

function nameFrom(said) {
  const m = said.match(NAME_RE);
  const raw = (m ? m[1] : said.replace(FILLER, ' ')).replace(/[.?!,]+/g, ' ').replace(/\s+/g, ' ').trim();
  return raw.split(' ').filter(Boolean).slice(0, 3)
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase()).join(' ');
}

exports.handler = async function (context, event, callback) {
  const twiml = new Twilio.twiml.VoiceResponse();
  const step = event.step || 'listen';
  const listen = (action, timeout) => twiml.gather({
    input: 'speech', speechTimeout: 'auto', timeout, language: context.LANGUAGE || 'en-US',
    actionOnEmptyResult: true, action,
  });
  if (step === 'listen') {
    listen('/intro?step=greet', parseInt(context.LISTEN_SECONDS || '4', 10));
    return callback(null, twiml);
  }
  if (step === 'greet') {
    twiml.play(context.GREETING_PATH);
    listen('/intro?step=ask', 5);
    return callback(null, twiml);
  }
  if (step === 'ask') {
    twiml.play(context.ASK_NAME_PATH);
    listen('/intro?step=name&try=1', 6);
    return callback(null, twiml);
  }
  const said = (event.SpeechResult || '').trim();
  const name = said ? nameFrom(said) : '';
  if (!name) {
    if (event.try === '1') {
      twiml.play(context.ASK_AGAIN_PATH);
      listen('/intro?step=name&try=2', 6);
      return callback(null, twiml);
    }
    await record(context, event.CallSid, { outcome: 'no_response' });
    twiml.play(context.BYE_PATH);
    twiml.hangup();
    return callback(null, twiml);
  }
  await record(context, event.CallSid, { outcome: 'name_given', name });
  const line = `Nice to meet you, ${name}. Thank you, and have a great day.`;
  twiml.play(`/say?k=${encodeURIComponent(context.SAY_TOKEN)}&text=${encodeURIComponent(line)}`);
  twiml.hangup();
  return callback(null, twiml);
};
